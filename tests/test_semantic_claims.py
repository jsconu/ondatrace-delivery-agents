"""Source -> inferred semantic claims -> human review, against real PostgreSQL."""
import json
import uuid

import pytest

from pmo_agents.evidence_extraction.tools import ExtractionContext, dispatch_tool_call, normalize_text
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.portfolio_intelligence.claims import detect_claim_conflicts, normalize_claim, record_claim, record_conflict_review
from pmo_agents.portfolio_intelligence.contradictions import promote_open_contradictions_to_attention
from pmo_agents.state_change_proposals import create_state_change_proposal
from tests.test_execution_graph import project, task


def message(conn, org_id, text, owner=None):
    return str(conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, actor_role, authority_scope, "
        "direct_observation, source_reliability, is_personal, owner_user_id) "
        "VALUES (%s, 'gmail', 'Source owner', %s, 'delivery_owner', 'delivery', true, .8, %s, %s) RETURNING id",
        (org_id, text, bool(owner), owner),
    ).fetchone()['id'])


def add_claim(conn, org, pid, predicate, value, *, owner=None, **kwargs):
    source = message(conn, org, f'{predicate}: {value}', owner)
    claim_id = record_claim(conn, org_id=org, project_id=pid, subject_type='project', subject_id=pid,
                            predicate=predicate, value=value, evidence_refs=[{'source': 'gmail', 'message_id': source}], **kwargs)
    return claim_id, source


def delivery_conflict(conn, org, owner=None):
    pid = project(conn, org, 'Customer Launch')
    first, source = add_claim(conn, org, pid, 'earliest_delivery_date', '2026-10-20', owner=owner)
    second, _ = add_claim(conn, org, pid, 'committed_delivery_date', '2026-10-19')
    assert detect_claim_conflicts(conn, org) == 1
    assert promote_open_contradictions_to_attention(conn, org) == 1
    conflict = conn.execute('SELECT * FROM contradiction_records WHERE org_id = %s', (org,)).fetchone()
    finding = conn.execute("SELECT * FROM portfolio_findings WHERE org_id = %s AND finding_type = 'contradiction'", (org,)).fetchone()
    return pid, conflict, finding, source


def test_claim_snapshots_are_idempotent_attributed_and_inferred(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Launch')
    cid, source = add_claim(pg_conn, org_id, pid, 'earliest_delivery_date', 'October 20, 2026')
    row = pg_conn.execute('SELECT * FROM evidence_claims WHERE id = %s', (cid,)).fetchone()
    assert row['normalized_value'] == '2026-10-20'
    assert row['authority_metadata']['verification'] == 'inferred'
    assert row['authority_metadata']['sources'][0]['actor_role'] == 'delivery_owner'
    again = record_claim(pg_conn, org_id=org_id, project_id=pid, subject_type='project', subject_id=pid,
                         predicate='earliest_delivery_date', value='2026-10-20',
                         evidence_refs=[{'inbox_message_id': source, 'authority': 'CEO'}])
    assert again == cid
    assert pg_conn.execute('SELECT * FROM evidence_claims WHERE id = %s', (cid,)).fetchone()['evidence_refs'] == row['evidence_refs']
    assert pg_conn.execute('SELECT target_completion_date FROM projects WHERE id = %s', (pid,)).fetchone()['target_completion_date'] is None



def test_cross_system_percent_complete_disagreement_becomes_one_reviewable_conflict(
    pg_conn, org_id, member_id
):
    pid = project(pg_conn, org_id, 'Progress launch')

    sources = []
    for source_name, body, value in [
        ('jira_signal', 'As of 2026-10-02, Jira reports Progress launch is 50% complete.', '50%'),
        ('smartsheet_signal', 'As of 2026-10-02, Smartsheet reports Progress launch is 65 percent complete.', '65 percent'),
    ]:
        message_id = str(pg_conn.execute(
            "INSERT INTO inbox_messages "
            "(org_id, source, author, body, actor_role, authority_scope, direct_observation, source_reliability) "
            "VALUES (%s, %s, 'Source owner', %s, 'delivery_owner', 'delivery', true, .8) RETURNING id",
            (org_id, source_name, body),
        ).fetchone()['id'])
        sources.append(message_id)
        assert record_claim(
            pg_conn, org_id=org_id, project_id=pid, subject_type='project', subject_id=pid,
            predicate='percent_complete', value=value,
            evidence_refs=[{'source': source_name, 'message_id': message_id}],
            period_start='2026-10-02', period_end='2026-10-02',
        )

    assert detect_claim_conflicts(pg_conn, org_id) == 1
    assert promote_open_contradictions_to_attention(pg_conn, org_id) == 1
    conflict = pg_conn.execute(
        "SELECT * FROM contradiction_records WHERE org_id = %s "
        "AND subject_type = 'project.percent_complete'",
        (org_id,),
    ).fetchone()
    assert conflict
    assert {claim['value'] for claim in conflict['claim_set']} == {'50%', '65%'}

    finding = pg_conn.execute(
        "SELECT * FROM portfolio_findings WHERE org_id = %s AND finding_type = 'contradiction'",
        (org_id,),
    ).fetchone()
    detail = AttentionView(pg_conn, org_id, member_id).item('finding', str(finding['id']))
    assert detail['headline'] == 'Conflicting percent complete for Progress launch'
    assert not detail['semantic_conflict'] and not detail['can_choose_value']
    assert {claim['value'] for claim in detail['claims']} == {'50%', '65%'}
    assert len(detail['evidence']) == 2
    assert not pg_conn.execute(
        "SELECT 1 FROM state_change_proposals WHERE org_id = %s", (org_id,)
    ).fetchone()


def test_equivalent_percent_complete_notation_does_not_create_false_conflict(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Progress launch')
    period = dict(period_start='2026-10-02', period_end='2026-10-02')
    add_claim(pg_conn, org_id, pid, 'percent_complete', '50%', **period)
    add_claim(pg_conn, org_id, pid, 'percent_complete', '50.0 percent', **period)
    assert detect_claim_conflicts(pg_conn, org_id) == 0


def test_progress_readings_on_different_as_of_dates_do_not_conflict(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Progress launch')
    add_claim(
        pg_conn, org_id, pid, 'percent_complete', '50%',
        period_start='2026-10-01', period_end='2026-10-01',
    )
    add_claim(
        pg_conn, org_id, pid, 'percent_complete', '65%',
        period_start='2026-10-02', period_end='2026-10-02',
    )
    assert detect_claim_conflicts(pg_conn, org_id) == 0


def test_budget_claims_normalize_equivalent_notation_before_conflict_review(pg_conn, org_id):
    assert normalize_claim('budget_estimate', '$500k')['normalized_value'] == 'USD 500,000'
    assert normalize_claim('budget_estimate', 'USD 500,000')['normalized_value'] == 'USD 500,000'
    assert normalize_claim('budget_estimate', '€500k')['normalized_value'] == 'EUR 500,000'
    assert normalize_claim('budget_estimate', 'about $500k')['normalized_value'] == 'about $500k'

    pid = project(pg_conn, org_id, 'Budget launch')
    add_claim(pg_conn, org_id, pid, 'budget_estimate', '$500k')
    add_claim(pg_conn, org_id, pid, 'budget_estimate', 'USD 500,000')
    assert detect_claim_conflicts(pg_conn, org_id) == 0

    add_claim(pg_conn, org_id, pid, 'budget_estimate', '$525k')
    assert detect_claim_conflicts(pg_conn, org_id) == 1
    conflict = pg_conn.execute(
        "SELECT * FROM contradiction_records WHERE org_id = %s AND subject_type = 'project.budget_estimate'",
        (org_id,),
    ).fetchone()
    assert conflict
    values = {claim['value'] for claim in conflict['claim_set']}
    assert values == {'USD 500,000', 'USD 525,000'}


def test_budget_estimate_above_approved_budget_is_a_reviewable_constraint(pg_conn, org_id, member_id):
    pid = project(pg_conn, org_id, 'Budget launch')
    add_claim(pg_conn, org_id, pid, 'approved_budget', 'USD 500,000')
    add_claim(pg_conn, org_id, pid, 'budget_estimate', '$525k')

    assert detect_claim_conflicts(pg_conn, org_id) == 1
    conflict = pg_conn.execute(
        "SELECT * FROM contradiction_records WHERE org_id = %s AND conflict_type = 'budget_constraint'",
        (org_id,),
    ).fetchone()
    assert conflict
    assert 'above the approved budget' in conflict['explanation']
    assert promote_open_contradictions_to_attention(pg_conn, org_id) == 1
    finding = pg_conn.execute(
        "SELECT * FROM portfolio_findings WHERE org_id = %s AND finding_type = 'contradiction'",
        (org_id,),
    ).fetchone()
    detail = AttentionView(pg_conn, org_id, member_id).item('finding', str(finding['id']))
    assert detail['headline'] == 'Budget estimate exceeds approved budget: Budget launch'
    assert detail['semantic_conflict'] and not detail['can_choose_value']
    assert {c['predicate'] for c in detail['claims']} == {'approved budget', 'budget estimate'}

    with pytest.raises(ValueError, match='Explain'):
        record_conflict_review(
            pg_conn, org_id=org_id, contradiction_id=str(conflict['id']),
            status='resolved', actor='reviewer', reason=' ',
        )
    assert pg_conn.execute(
        'SELECT target_completion_date FROM projects WHERE id = %s', (pid,)
    ).fetchone()['target_completion_date'] is None


def test_budget_constraint_does_not_compare_different_or_implicit_currencies(pg_conn, org_id):
    cross = project(pg_conn, org_id, 'Cross-currency budget')
    add_claim(pg_conn, org_id, cross, 'approved_budget', 'USD 500,000')
    add_claim(pg_conn, org_id, cross, 'budget_estimate', 'EUR 525,000')

    narrative = project(pg_conn, org_id, 'Narrative budget')
    add_claim(pg_conn, org_id, narrative, 'approved_budget', '$500k')
    add_claim(pg_conn, org_id, narrative, 'budget_estimate', 'about $525k')

    assert detect_claim_conflicts(pg_conn, org_id) == 0
    assert not pg_conn.execute(
        "SELECT 1 FROM contradiction_records WHERE org_id = %s AND conflict_type = 'budget_constraint'",
        (org_id,),
    ).fetchone()


def test_delivery_conflict_is_stable_and_requires_human_resolution(pg_conn, org_id, member_id):
    pid, conflict, finding, _ = delivery_conflict(pg_conn, org_id)
    detail = AttentionView(pg_conn, org_id, member_id).item('finding', str(finding['id']))
    assert detail['semantic_conflict'] and not detail['can_choose_value']
    assert 'after the customer commitment' in detail['why'] and len(detail['evidence']) == 2
    assert detect_claim_conflicts(pg_conn, org_id) == 0
    assert promote_open_contradictions_to_attention(pg_conn, org_id) == 0
    with pytest.raises(ValueError, match='Explain'):
        record_conflict_review(pg_conn, org_id=org_id, contradiction_id=str(conflict['id']), status='resolved', actor='reviewer', reason=' ')
    record_conflict_review(pg_conn, org_id=org_id, contradiction_id=str(conflict['id']), status='resolved', actor='reviewer', reason='Customer agreed to revisit the commitment.')
    assert detect_claim_conflicts(pg_conn, org_id) == 0
    assert promote_open_contradictions_to_attention(pg_conn, org_id) == 0
    assert pg_conn.execute('SELECT status FROM contradiction_records WHERE id = %s', (conflict['id'],)).fetchone()['status'] == 'resolved'
    decision = pg_conn.execute('SELECT * FROM decision_records WHERE org_id = %s', (org_id,)).fetchone()
    assert decision['actor'] == 'reviewer'
    assert len([r for r in decision['evidence_refs'] if r.get('message_id')]) == 2
    assert {'contradiction_id': str(conflict['id'])} in decision['evidence_refs']
    assert pg_conn.execute('SELECT target_completion_date FROM projects WHERE id = %s', (pid,)).fetchone()['target_completion_date'] is None


def test_private_evidence_is_private_through_review_and_source_deletion(pg_conn, org_id, member_id):
    owner = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('private-claims@example.com', 'x') RETURNING id").fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s)', (org_id, owner))
    _, conflict, finding, source = delivery_conflict(pg_conn, org_id, owner)
    fid = str(finding['id'])
    assert AttentionView(pg_conn, org_id, member_id).item('finding', fid) is None
    assert AttentionView(pg_conn, org_id, owner).item('finding', fid) is not None
    record_conflict_review(pg_conn, org_id=org_id, contradiction_id=str(conflict['id']), status='dismissed', actor='reviewer', reason='Not relevant')
    did = str(pg_conn.execute('SELECT id FROM decision_records WHERE org_id = %s', (org_id,)).fetchone()['id'])
    assert AttentionView(pg_conn, org_id, member_id).item('decision', did) is None
    pg_conn.execute('DELETE FROM inbox_messages WHERE id = %s', (source,))
    assert AttentionView(pg_conn, org_id, owner).item('finding', fid) is None
    assert AttentionView(pg_conn, org_id, member_id).item('decision', did) is None


def test_org_subject_and_source_boundaries(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Launch')
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()['id'])
    foreign_pid = project(pg_conn, other, 'Foreign')
    foreign_message = message(pg_conn, other, 'Secret')
    args = dict(org_id=org_id, project_id=pid, subject_type='project', subject_id=pid,
                predicate='status', value='done', evidence_refs=[{'message_id': foreign_message}])
    assert record_claim(pg_conn, **args) is None
    with pytest.raises(ValueError):
        record_claim(pg_conn, **{**args, 'subject_type': 'task', 'subject_id': task(pg_conn, foreign_pid, 'Foreign task')})
    with pytest.raises(ValueError):
        record_claim(pg_conn, **{**args, 'subject_id': 'bad-uuid'})
    assert not pg_conn.execute('SELECT 1 FROM evidence_claims WHERE org_id = %s', (org_id,)).fetchone()


def test_three_same_field_sources_become_one_reviewable_cluster(pg_conn, org_id, member_id):
    pid = project(pg_conn, org_id, 'Launch')
    for day in (10, 11, 12):
        add_claim(pg_conn, org_id, pid, 'target_completion_date', f'2026-10-{day}')

    assert detect_claim_conflicts(pg_conn, org_id) == 1
    row = pg_conn.execute(
        "SELECT * FROM contradiction_records WHERE org_id = %s AND conflict_type = 'value'",
        (org_id,),
    ).fetchone()
    assert len(row['claim_set']) == 3
    assert {claim['value'] for claim in row['claim_set']} == {
        '2026-10-10', '2026-10-11', '2026-10-12'
    }
    assert pg_conn.execute(
        'SELECT count(*) AS n FROM contradiction_records WHERE org_id = %s',
        (org_id,),
    ).fetchone()['n'] == 1

    assert promote_open_contradictions_to_attention(pg_conn, org_id) == 1
    finding = pg_conn.execute(
        "SELECT id FROM portfolio_findings WHERE org_id = %s AND finding_type = 'contradiction'",
        (org_id,),
    ).fetchone()
    detail = AttentionView(pg_conn, org_id, member_id).item('finding', str(finding['id']))
    assert len(detail['claims']) == 3
    assert '3 sources give 3 conflicting values' in str(detail['reasoning'])


def test_open_value_cluster_expands_in_place_when_third_source_arrives(pg_conn, org_id, member_id):
    pid = project(pg_conn, org_id, 'Launch')
    add_claim(pg_conn, org_id, pid, 'target_completion_date', '2026-10-10')
    add_claim(pg_conn, org_id, pid, 'target_completion_date', '2026-10-11')
    assert detect_claim_conflicts(pg_conn, org_id) == 1
    assert promote_open_contradictions_to_attention(pg_conn, org_id) == 1
    original = pg_conn.execute(
        "SELECT * FROM contradiction_records WHERE org_id = %s AND conflict_type = 'value'",
        (org_id,),
    ).fetchone()
    finding = pg_conn.execute(
        "SELECT id FROM portfolio_findings WHERE org_id = %s AND finding_type = 'contradiction'",
        (org_id,),
    ).fetchone()

    add_claim(pg_conn, org_id, pid, 'target_completion_date', '2026-10-12')
    assert detect_claim_conflicts(pg_conn, org_id) == 0
    expanded = pg_conn.execute(
        "SELECT * FROM contradiction_records WHERE org_id = %s AND status = 'open'",
        (org_id,),
    ).fetchone()
    assert expanded['id'] == original['id']
    assert len(expanded['claim_set']) == 3
    assert pg_conn.execute(
        'SELECT count(*) AS n FROM contradiction_records WHERE org_id = %s',
        (org_id,),
    ).fetchone()['n'] == 1
    assert promote_open_contradictions_to_attention(pg_conn, org_id) == 0
    detail = AttentionView(pg_conn, org_id, member_id).item('finding', str(finding['id']))
    assert len(detail['claims']) == 3


def test_new_source_after_human_resolution_opens_fresh_value_cluster(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Launch')
    add_claim(pg_conn, org_id, pid, 'target_completion_date', '2026-10-10')
    add_claim(pg_conn, org_id, pid, 'target_completion_date', '2026-10-11')
    assert detect_claim_conflicts(pg_conn, org_id) == 1
    original = pg_conn.execute(
        "SELECT * FROM contradiction_records WHERE org_id = %s",
        (org_id,),
    ).fetchone()
    record_conflict_review(
        pg_conn, org_id=org_id, contradiction_id=str(original['id']),
        status='resolved', actor='reviewer', reason='Working date agreed.',
    )

    add_claim(pg_conn, org_id, pid, 'target_completion_date', '2026-10-12')
    assert detect_claim_conflicts(pg_conn, org_id) == 1
    rows = pg_conn.execute(
        "SELECT * FROM contradiction_records WHERE org_id = %s ORDER BY created_at, id",
        (org_id,),
    ).fetchall()
    assert len(rows) == 2
    assert {row['status'] for row in rows} == {'resolved', 'open'}
    open_row = next(row for row in rows if row['status'] == 'open')
    assert len(open_row['claim_set']) == 3
    assert open_row['id'] != original['id']


def test_third_private_source_restricts_entire_value_cluster(pg_conn, org_id, member_id):
    pid = project(pg_conn, org_id, 'Launch')
    owner = str(pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('cluster-owner@example.com', 'x') RETURNING id"
    ).fetchone()['id'])
    pg_conn.execute(
        'INSERT INTO user_orgs (org_id, user_id, can_access_portfolio) VALUES (%s, %s, true)',
        (org_id, owner),
    )
    add_claim(pg_conn, org_id, pid, 'target_completion_date', '2026-10-10')
    add_claim(pg_conn, org_id, pid, 'target_completion_date', '2026-10-11')
    _, private_message = add_claim(
        pg_conn, org_id, pid, 'target_completion_date', '2026-10-12', owner=owner
    )
    assert detect_claim_conflicts(pg_conn, org_id) == 1
    assert promote_open_contradictions_to_attention(pg_conn, org_id) == 1
    finding = pg_conn.execute(
        "SELECT id FROM portfolio_findings WHERE org_id = %s AND finding_type = 'contradiction'",
        (org_id,),
    ).fetchone()
    assert AttentionView(pg_conn, org_id, member_id).item('finding', str(finding['id'])) is None
    owner_detail = AttentionView(pg_conn, org_id, owner).item('finding', str(finding['id']))
    assert owner_detail is not None and len(owner_detail['claims']) == 3
    assert any(ev.get('message_id') == private_message for ev in [
        ref for claim in pg_conn.execute(
            "SELECT claim_set FROM contradiction_records WHERE org_id = %s", (org_id,)
        ).fetchone()['claim_set'] for ref in claim.get('evidence_refs', [])
    ])


def test_bad_legacy_proposal_does_not_block_other_claims(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Launch')
    create_state_change_proposal(pg_conn, org_id=org_id, project_id=pid, target_type='task', target_id=str(uuid.uuid4()),
                                field_name='status', proposed_value='done', rationale='Deleted task')
    create_state_change_proposal(pg_conn, org_id=org_id, project_id=pid, target_type='project', field_name='status',
                                proposed_value='done', evidence_refs=[{'message_id': 'malformed'}], rationale='Bad reference')
    add_claim(pg_conn, org_id, pid, 'earliest_delivery_date', '2026-10-20')
    add_claim(pg_conn, org_id, pid, 'committed_delivery_date', '2026-10-19')
    assert detect_claim_conflicts(pg_conn, org_id) == 1


def test_operational_state_conflicts_are_source_backed_and_reviewable(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Launch')
    add_claim(pg_conn, org_id, pid, 'approval_status', 'approved')
    add_claim(pg_conn, org_id, pid, 'approval_status', 'pending approval')
    add_claim(pg_conn, org_id, pid, 'availability_status', 'available')
    add_claim(pg_conn, org_id, pid, 'availability_status', 'OOO')

    assert detect_claim_conflicts(pg_conn, org_id) == 2
    rows = pg_conn.execute(
        "SELECT conflict_type, subject_type, claim_a, claim_b FROM contradiction_records "
        "WHERE org_id = %s ORDER BY created_at",
        (org_id,),
    ).fetchall()
    assert {r['conflict_type'] for r in rows} == {'value'}
    subjects = {r['subject_type'] for r in rows}
    assert 'project.approval_status' in subjects
    assert 'project.availability_status' in subjects
    values = {
        frozenset((r['claim_a']['value'], r['claim_b']['value']))
        for r in rows
    }
    assert frozenset(('approved', 'pending')) in values
    assert frozenset(('available', 'unavailable')) in values


def test_resource_capacity_compares_only_matching_periods(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Launch')
    for predicate, value, start, end in [('required_hours_per_week', '40', '2026-10-01', '2026-10-07'),
                                         ('available_hours_per_week', '32', '2026-10-08', '2026-10-14')]:
        add_claim(pg_conn, org_id, pid, predicate, value, period_start=start, period_end=end)
    assert detect_claim_conflicts(pg_conn, org_id) == 0
    add_claim(pg_conn, org_id, pid, 'available_hours_per_week', '32', period_start='2026-10-01', period_end='2026-10-07')
    assert detect_claim_conflicts(pg_conn, org_id) == 1
    assert pg_conn.execute('SELECT conflict_type FROM contradiction_records WHERE org_id = %s', (org_id,)).fetchone()['conflict_type'] == 'resource_capacity'


def context(conn, org, pid, text):
    source = message(conn, org, text)
    return ExtractionContext(org_id=org, project_id=pid, proposed_by='test', text_norm=normalize_text(text),
                             base_ref={'source': 'gmail', 'message_id': source}, native_tasks_by_id={})


def test_extraction_grounds_claim_value_and_keeps_it_inferred(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Launch')
    text = 'The earliest delivery is October 20, 2026.'
    ctx = context(pg_conn, org_id, pid, text)
    args = dict(subject_type='project', predicate='earliest_delivery_date', value='October 20, 2026', excerpt=text)
    result = dispatch_tool_call(pg_conn, ctx, 'record_claim', args)
    assert result['verification'] == 'inferred'
    assert dispatch_tool_call(pg_conn, ctx, 'record_claim', args)['claim_id'] == result['claim_id']
    for changed in ({'value': '2026-10-21'}, {'excerpt': 'Invented evidence'}, {'subject_type': 'task', 'task_id': str(uuid.uuid4())}):
        assert 'error' in dispatch_tool_call(pg_conn, ctx, 'record_claim', {**args, **changed})
    assert not pg_conn.execute('SELECT 1 FROM state_change_proposals WHERE org_id = %s', (org_id,)).fetchone()


def test_conflicting_task_updates_from_independent_evidence_are_not_deduplicated(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Launch')
    tid = task(pg_conn, pid, 'Publish')
    for value in ('done', 'blocked'):
        text = f'Publish is {value}.'
        ctx = context(pg_conn, org_id, pid, text)
        ctx.native_tasks_by_id[tid] = dict(id=tid, status='in_progress')
        args = dict(task_id=tid, field='status', new_value=value, rationale=text, excerpt=text)
        assert dispatch_tool_call(pg_conn, ctx, 'suggest_task_update', args)['proposed'] == 'task_update'
        assert dispatch_tool_call(pg_conn, ctx, 'suggest_task_update', args)['skipped']
    assert detect_claim_conflicts(pg_conn, org_id) == 1
    assert pg_conn.execute('SELECT status FROM tasks WHERE id = %s', (tid,)).fetchone()['status'] == 'in_progress'


def test_extraction_keeps_the_complete_supporting_quote(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Launch')
    text = 'Background context. ' * 25 + 'The earliest delivery is October 20, 2026.'
    ctx = context(pg_conn, org_id, pid, text)
    args = dict(subject_type='project', predicate='earliest_delivery_date', value='October 20, 2026', excerpt=text)
    assert 'at most 300' in dispatch_tool_call(pg_conn, ctx, 'record_claim', args)['error']
    assert 'claim_id' in dispatch_tool_call(pg_conn, ctx, 'record_claim', {**args, 'excerpt': 'The earliest delivery is October 20, 2026.'})


def test_audit_failure_rolls_back_review(pg_conn, org_id, monkeypatch):
    _, conflict, _, _ = delivery_conflict(pg_conn, org_id)
    def fail(*args, **kwargs):
        raise RuntimeError('audit failed')
    monkeypatch.setattr('pmo_agents.decisions.create_decision', fail)
    with pytest.raises(RuntimeError):
        record_conflict_review(pg_conn, org_id=org_id, contradiction_id=str(conflict['id']), status='resolved', actor='reviewer', reason='Reviewed')
    assert pg_conn.execute('SELECT status FROM contradiction_records WHERE id = %s', (conflict['id'],)).fetchone()['status'] == 'open'


def test_extraction_agent_automatically_promotes_grounded_constraint_conflicts(pg_conn, org_id):
    from pmo_agents.evidence_extraction.agent import extract_proposals
    from pmo_agents.evidence_extraction.tools import EvidenceSegment
    from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result
    pid = project(pg_conn, org_id, 'Launch')
    delivery = 'Earliest delivery is October 20, 2026.'
    commitment = 'We committed to the customer for October 19, 2026.'
    segments = [EvidenceSegment(text_norm=normalize_text(text), ref={'source': 'gmail'},
                                inbox_message_id=message(pg_conn, org_id, text)) for text in (delivery, commitment)]
    llm = FakeLLMClient([
        tool_call_result([
            ('c1', 'record_claim', dict(subject_type='project', predicate='earliest_delivery_date', value='October 20, 2026', excerpt=delivery)),
            ('c2', 'record_claim', dict(subject_type='project', predicate='committed_delivery_date', value='October 19, 2026', excerpt=commitment)),
        ]), text_result('Recorded both claims for review.'),
    ])
    ctx = extract_proposals(pg_conn, org_id=org_id, project_id=pid, heading='Launch', text=delivery + '\n' + commitment,
                            source='source messages', base_ref={}, proposed_by='test', llm_client=llm, segments=segments)
    assert ctx.claims_created == 2 and ctx.proposals_created == 0
    conflict = pg_conn.execute('SELECT * FROM contradiction_records WHERE org_id = %s', (org_id,)).fetchone()
    assert conflict['conflict_type'] == 'delivery_commitment'
    sources = {c['evidence_refs'][0]['message_id'] for c in (conflict['claim_a'], conflict['claim_b'])}
    assert sources == {s.inbox_message_id for s in segments}
    assert pg_conn.execute("SELECT count(*) AS n FROM portfolio_findings WHERE org_id = %s AND status = 'open'", (org_id,)).fetchone()['n'] == 1


def test_extraction_agent_promotes_explicit_budget_constraint_without_state_change(pg_conn, org_id):
    from pmo_agents.evidence_extraction.agent import extract_proposals
    from pmo_agents.evidence_extraction.tools import EvidenceSegment
    from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result

    pid = project(pg_conn, org_id, 'Budget launch')
    approved = 'The approved project budget is USD 500,000.'
    estimate = 'The current project estimate is $525k.'
    segments = [
        EvidenceSegment(
            text_norm=normalize_text(text),
            ref={'source': 'gmail'},
            inbox_message_id=message(pg_conn, org_id, text),
        )
        for text in (approved, estimate)
    ]
    llm = FakeLLMClient([
        tool_call_result([
            ('c1', 'record_claim', dict(
                subject_type='project', predicate='approved_budget',
                value='USD 500,000', excerpt=approved,
            )),
            ('c2', 'record_claim', dict(
                subject_type='project', predicate='budget_estimate',
                value='$525k', excerpt=estimate,
            )),
        ]),
        text_result('Recorded the approved budget and current estimate for review.'),
    ])

    ctx = extract_proposals(
        pg_conn, org_id=org_id, project_id=pid, heading='Budget evidence',
        text=approved + '\n' + estimate, source='source messages', base_ref={},
        proposed_by='test', llm_client=llm, segments=segments,
    )

    assert ctx.claims_created == 2 and ctx.proposals_created == 0
    conflict = pg_conn.execute(
        "SELECT * FROM contradiction_records WHERE org_id = %s AND conflict_type = 'budget_constraint'",
        (org_id,),
    ).fetchone()
    assert conflict
    assert {c['predicate'] for c in (conflict['claim_a'], conflict['claim_b'])} == {
        'approved_budget', 'budget_estimate'
    }
    assert pg_conn.execute(
        "SELECT count(*) AS n FROM portfolio_findings WHERE org_id = %s AND status = 'open'",
        (org_id,),
    ).fetchone()['n'] == 1


def test_extraction_agent_promotes_explicit_progress_disagreement_without_state_change(pg_conn, org_id):
    from pmo_agents.evidence_extraction.agent import extract_proposals
    from pmo_agents.evidence_extraction.tools import EvidenceSegment
    from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result

    pid = project(pg_conn, org_id, 'Progress launch')
    jira = 'As of 2026-10-02, Jira reports Progress launch is 50% complete.'
    sheet = 'As of 2026-10-02, Smartsheet reports Progress launch is 65 percent complete.'
    segments = [
        EvidenceSegment(
            text_norm=normalize_text(jira),
            ref={'source': 'jira_signal'},
            inbox_message_id=message(pg_conn, org_id, jira),
        ),
        EvidenceSegment(
            text_norm=normalize_text(sheet),
            ref={'source': 'smartsheet_signal'},
            inbox_message_id=message(pg_conn, org_id, sheet),
        ),
    ]
    llm = FakeLLMClient([
        tool_call_result([
            ('c1', 'record_claim', dict(
                subject_type='project', predicate='percent_complete', value='50%',
                period_start='2026-10-02', period_end='2026-10-02', excerpt=jira,
            )),
            ('c2', 'record_claim', dict(
                subject_type='project', predicate='percent_complete', value='65 percent',
                period_start='2026-10-02', period_end='2026-10-02', excerpt=sheet,
            )),
        ]),
        text_result('Recorded both explicit progress readings for review.'),
    ])

    ctx = extract_proposals(
        pg_conn, org_id=org_id, project_id=pid, heading='Progress evidence',
        text=jira + '\n' + sheet, source='source messages', base_ref={},
        proposed_by='test', llm_client=llm, segments=segments,
    )

    assert ctx.claims_created == 2 and ctx.proposals_created == 0
    conflict = pg_conn.execute(
        "SELECT * FROM contradiction_records WHERE org_id = %s "
        "AND subject_type = 'project.percent_complete'",
        (org_id,),
    ).fetchone()
    assert conflict
    assert {claim['value'] for claim in conflict['claim_set']} == {'50%', '65%'}
    assert pg_conn.execute(
        "SELECT count(*) AS n FROM portfolio_findings WHERE org_id = %s AND status = 'open'",
        (org_id,),
    ).fetchone()['n'] == 1
    assert not pg_conn.execute(
        "SELECT 1 FROM state_change_proposals WHERE org_id = %s", (org_id,)
    ).fetchone()


def test_task_planned_start_after_due_date_is_a_constraint_conflict(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Launch')
    tid = task(pg_conn, pid, 'Cutover')
    for predicate, value in [('planned_start_date', '2026-10-22'), ('due_date', '2026-10-20')]:
        source = message(pg_conn, org_id, f'{predicate}: {value}')
        assert record_claim(
            pg_conn, org_id=org_id, project_id=pid, subject_type='task', subject_id=tid,
            predicate=predicate, value=value,
            evidence_refs=[{'source': 'jira', 'message_id': source}],
        )

    assert detect_claim_conflicts(pg_conn, org_id) == 1
    row = pg_conn.execute(
        "SELECT * FROM contradiction_records WHERE org_id = %s AND conflict_type = 'schedule_order'",
        (org_id,),
    ).fetchone()
    assert row is not None
    assert row['subject_key'] == tid
    assert 'after the due date' in row['explanation']


def test_project_target_after_customer_commitment_is_flagged(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Customer Launch')
    add_claim(pg_conn, org_id, pid, 'target_completion_date', '2026-10-22')
    add_claim(pg_conn, org_id, pid, 'committed_delivery_date', '2026-10-20')

    assert detect_claim_conflicts(pg_conn, org_id) == 1
    row = pg_conn.execute(
        "SELECT * FROM contradiction_records WHERE org_id = %s AND conflict_type = 'commitment_plan_gap'",
        (org_id,),
    ).fetchone()
    assert row is not None
    assert 'after the customer commitment' in row['explanation']



def test_smartsheet_delivery_vs_salesforce_commitment_becomes_private_cross_system_attention(
    pg_conn, org_id, member_id,
):
    pid = project(pg_conn, org_id, 'Customer Launch')
    smartsheet_url = 'https://app.smartsheet.com/sheets/abc?rowId=9001'
    salesforce_url = 'https://example.my.salesforce.com/lightning/r/Opportunity/006000000000001AAA/view'

    def personal_source(source, body, url):
        return str(pg_conn.execute(
            """INSERT INTO inbox_messages
               (org_id, source, author, body, source_url, is_personal, owner_user_id)
               VALUES (%s, %s, 'Program owner', %s, %s, true, %s)
               RETURNING id""",
            (org_id, source, body, url, member_id),
        ).fetchone()['id'])

    sheet_message = personal_source(
        'smartsheet_signal',
        'Customer Launch Plan: earliest delivery is November 5, 2026.',
        smartsheet_url,
    )
    crm_message = personal_source(
        'salesforce_signal',
        'Opportunity: Acme renewal. Customer commitment is October 20, 2026.',
        salesforce_url,
    )

    record_claim(
        pg_conn, org_id=org_id, project_id=pid, subject_type='project', subject_id=pid,
        predicate='earliest_delivery_date', value='2026-11-05',
        evidence_refs=[{'source': 'smartsheet_signal', 'message_id': sheet_message}],
    )
    record_claim(
        pg_conn, org_id=org_id, project_id=pid, subject_type='project', subject_id=pid,
        predicate='committed_delivery_date', value='2026-10-20',
        evidence_refs=[{'source': 'salesforce_signal', 'message_id': crm_message}],
    )

    assert detect_claim_conflicts(pg_conn, org_id) == 1
    assert promote_open_contradictions_to_attention(pg_conn, org_id) == 1
    finding = pg_conn.execute(
        "SELECT * FROM portfolio_findings WHERE org_id = %s AND finding_type = 'contradiction'",
        (org_id,),
    ).fetchone()

    detail = AttentionView(pg_conn, org_id, member_id).item('finding', str(finding['id']))
    assert detail is not None
    assert detail['semantic_conflict'] is True
    assert detail['can_choose_value'] is False
    assert 'after the customer commitment' in detail['why']
    assert {e.get('url') for e in detail['evidence'] if e.get('url')} == {
        smartsheet_url, salesforce_url,
    }

    outsider = str(pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('cross-system-outsider@example.com', 'x') RETURNING id"
    ).fetchone()['id'])
    pg_conn.execute(
        "INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)",
        (outsider, org_id),
    )
    assert AttentionView(pg_conn, org_id, outsider).item('finding', str(finding['id'])) is None
