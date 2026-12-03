from copy import deepcopy
from datetime import date, datetime, timezone
import json

import pytest

from pmo_agents.portfolio_intelligence import materiality
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.state_change_proposals import create_state_change_proposal
from tests.test_execution_graph import project, task
from tests.test_semantic_claims import message

NOW = datetime(2026, 10, 1, tzinfo=timezone.utc)


@pytest.mark.parametrize('limit', [1, 7, 55, 1000])
def test_streamed_selection_matches_complete_ranking_and_equal_score_order(limit):
    items = [dict(id=str(i), kind='shared_risk', severity='critical' if i % 37 == 0 else 'medium',
                  confidence=(i % 4) / 3, project_ids=['one', 'two'] if i % 2 else ['one'],
                  first_observed_at=NOW) for i in range(700)]
    items.append(dict(id='urgent', kind='proposed_change', severity='medium', detail_type='proposal',
                      proposal=dict(field_name='due_date', proposed_value='2026-10-01')))
    params = dict(now=NOW, my_projects={'one'}, adjustments={'shared_risk': -4})
    expected = materiality.rank_items(deepcopy(items), **params)[:limit]
    actual = materiality.select_top((item for item in deepcopy(items)), limit, **params)
    assert actual == expected


def test_selection_does_not_retain_the_whole_candidate_stream():
    live = peak = 0
    class Candidate(dict):
        def __init__(self, index):
            nonlocal live, peak
            super().__init__(id=str(index), kind='shared_risk', severity='medium')
            live += 1
            peak = max(peak, live)
        def __del__(self):
            nonlocal live
            live -= 1
    result = materiality.select_top((Candidate(i) for i in range(10000)), 7, now=NOW)
    assert [i['id'] for i in result] == [str(i) for i in range(7)]
    assert peak < 20 and live == 7
    assert materiality.select_top(iter(result), 0) == []


def findings(conn, org, pid, amount, *, refs=None, severity='low'):
    return conn.execute('INSERT INTO portfolio_findings '
        '(org_id, finding_type, severity, headline, explanation, affected_project_ids, evidence_refs) '
        "SELECT %s, 'shared_risk', %s, 'Finding ' || i, 'Evidence', %s::jsonb, %s::jsonb "
        'FROM generate_series(1, %s) AS i RETURNING id',
        (org, severity, json.dumps([pid]), json.dumps(refs or []), amount)).fetchall()


def test_summary_and_count_include_more_than_500_visible_items_in_bounded_permission_batches(pg_conn, org_id, member_id):
    pid = project(pg_conn, org_id, 'Launch')
    findings(pg_conn, org_id, pid, 1200)
    view = AttentionView(pg_conn, org_id, member_id)
    original = view._visible
    sizes = []
    def visible(keys):
        sizes.append(len(keys))
        return original(keys)
    view._visible = visible
    assert view.summary_by_project() == {pid: dict(count=1200, decision_needed=False, severity='low')}
    assert view.count() == 1200 and view.count(project_ids=[]) == 0
    assert max(sizes) <= 50 and len(view.queue(limit=7)) == 7
    assert view._private == set()


def test_identical_open_concerns_are_one_attention_item_and_one_count(pg_conn, org_id, member_id):
    pid = project(pg_conn, org_id, 'Launch')
    for _ in range(2):
        pg_conn.execute(
            "INSERT INTO portfolio_findings "
            "(org_id, finding_type, severity, headline, explanation, suggested_action, affected_project_ids, evidence_refs) "
            "VALUES (%s, 'portfolio_insight', 'medium', 'Launch dependency is late', 'Provider is late.', "
            "'Confirm the recovery date.', %s::jsonb, '[]'::jsonb)",
            (org_id, json.dumps([pid])),
        )

    view = AttentionView(pg_conn, org_id, member_id)
    queue = view.queue(limit=10)

    assert len(queue) == 1
    assert view.count() == 1
    assert view.summary_by_project() == {pid: dict(count=1, decision_needed=False, severity='medium')}
    leader = view.leader_queue()
    assert leader['lead_total'] == 0
    assert leader['project_groups'][0]['count'] == 1 and len(leader['project_groups'][0]['items']) == 1


def test_hidden_items_never_rank_or_starve_later_visible_proposals_and_counts(pg_conn, org_id, member_id, monkeypatch):
    pid = project(pg_conn, org_id, 'Launch')
    owner = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('stream-owner@example.com', 'x') RETURNING id").fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s)', (org_id, owner))
    private = message(pg_conn, org_id, 'Personal evidence', owner)
    hidden = findings(pg_conn, org_id, pid, 101, refs=[{'message_id': private}], severity='critical')
    findings(pg_conn, org_id, pid, 80)
    tid = task(pg_conn, pid, 'Deliver now')
    urgent = create_state_change_proposal(pg_conn, org_id=org_id, project_id=pid, target_type='task', target_id=tid,
        field_name='due_date', proposed_value=date.today().isoformat(), rationale='Due')
    scored = []
    original = materiality.score_item
    def score(item, **kwargs):
        scored.append(str(item['id']))
        return original(item, **kwargs)
    monkeypatch.setattr(materiality, 'score_item', score)
    view = AttentionView(pg_conn, org_id, member_id)
    assert view.queue(limit=1)[0]['id'] == urgent
    assert len(scored) == 81 and not {str(r['id']) for r in hidden} & set(scored)
    assert view.count() == 81 and view.summary_by_project()[pid]['count'] == 81
    assert AttentionView(pg_conn, org_id, owner).count() == 182


def test_selected_personal_items_keep_only_you_after_page_cache_is_pruned(pg_conn, org_id, member_id):
    from pmo_agents.source_access import set_message_access
    pid = project(pg_conn, org_id, 'Launch')
    mid = message(pg_conn, org_id, 'Personal evidence', member_id)
    findings(pg_conn, org_id, pid, 160, refs=[{'message_id': mid}])
    view = AttentionView(pg_conn, org_id, member_id)
    selected = view.queue(limit=3)
    assert len(selected) == 3 and all(item['only_you'] for item in selected)
    assert view._private == set()
    assert view.item('finding', selected[0]['id'])['only_you']
    set_message_access(pg_conn, org_id, mid, actor_user_id=member_id, mode='revoked')
    assert view.queue() == [] and view.count() == 0 and view.summary_by_project() == {}


def test_other_organization_display_metadata_is_never_followed(pg_conn, org_id, member_id):
    from tests.test_semantic_claims import delivery_conflict
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()['id'])
    foreign, conflict, _, _ = delivery_conflict(pg_conn, other)
    pg_conn.execute("UPDATE projects SET project_name = 'Confidential acquisition' WHERE id = %s", (foreign,))
    own = project(pg_conn, org_id, 'Local')
    findings(pg_conn, org_id, foreign, 1)
    pg_conn.execute("INSERT INTO portfolio_findings (org_id, finding_type, severity, headline, explanation, affected_project_ids, evidence_refs) "
        "VALUES (%s, 'contradiction', 'high', 'Local check', 'Local evidence only', %s::jsonb, %s::jsonb)",
        (org_id, json.dumps([own]), json.dumps([{'contradiction_id': str(conflict['id'])}])))
    items = AttentionView(pg_conn, org_id, member_id).queue(limit=10)
    assert 'Confidential acquisition' not in str(items)
    local_check = next(item for item in items if item['kind'] == 'contradiction')
    assert local_check['why'] == 'Local evidence only'


def test_leader_stream_counts_all_groups_and_selects_late_critical_item(pg_conn, org_id, member_id):
    busy = project(pg_conn, org_id, 'Busy')
    small = project(pg_conn, org_id, 'Small')
    findings(pg_conn, org_id, busy, 1200)
    pg_conn.execute("UPDATE portfolio_findings SET finding_type = 'outcome_follow_up' WHERE org_id = %s", (org_id,))
    lone = findings(pg_conn, org_id, small, 1)[0]['id']
    pg_conn.execute("UPDATE portfolio_findings SET finding_type = 'outcome_follow_up' WHERE id = %s", (lone,))
    findings(pg_conn, org_id, busy, 600)  # portfolio lead items, not project group items
    critical = str(findings(pg_conn, org_id, busy, 1, severity='critical')[0]['id'])
    view = AttentionView(pg_conn, org_id, member_id)
    leader = view.leader_queue()
    assert leader['lead_total'] == 601 and len(leader['lead']) == 7
    assert str(leader['lead'][0]['id']) == critical
    groups = {g['id']: g for g in leader['project_groups']}
    assert groups[busy]['count'] == 1200 and len(groups[busy]['items']) == 3
    assert groups[small]['count'] == 1 and str(groups[small]['items'][0]['id']) == str(lone)
    assert leader['shown'] == 11 and view.count() == 1802 and view._private == set()


def test_leader_groups_obey_member_scope_and_personal_source_access(pg_conn, org_id, member_id):
    from pmo_agents.project_members import set_project_member
    mine = project(pg_conn, org_id, 'Mine')
    other = project(pg_conn, org_id, 'Other')
    owner = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('lead-owner@example.com', 'x') RETURNING id").fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s)', (org_id, owner))
    private = message(pg_conn, org_id, 'Personal evidence', owner)
    findings(pg_conn, org_id, mine, 75)
    findings(pg_conn, org_id, other, 1)
    findings(pg_conn, org_id, mine, 60, refs=[{'message_id': private}], severity='critical')
    pg_conn.execute('UPDATE user_orgs SET can_access_portfolio = false WHERE org_id = %s AND user_id = %s', (org_id, member_id))
    set_project_member(pg_conn, org_id, mine, member_id, 'manager')
    view = AttentionView.for_member(pg_conn, org_id, member_id)
    assert view.leader_queue()['lead_total'] == view.count() == 75
    assert view.summary_by_project() == {mine: dict(count=75, decision_needed=False, severity='low')}
    assert all(i['project_ids'] == [mine] for i in view.leader_queue()['lead'])
