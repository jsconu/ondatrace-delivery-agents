import json

import pytest
from psycopg.errors import ForeignKeyViolation

from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.portfolio_intelligence.decision_diffusion import refresh_decision_impacts
from pmo_agents.portfolio_intelligence.execution_graph import refresh_execution_graph
from pmo_agents.portfolio_intelligence.claims import record_claim
from pmo_agents.state_change_execution import accept_state_change_proposal
from pmo_agents.state_change_proposals import review_state_change_proposal
from pmo_agents.schedule.sources import record_task_source
from tests.test_decision_diffusion import approved_change
from tests.test_execution_graph import project, task
from tests.test_semantic_claims import message


def relationship(conn, org, source, target, refs=None):
    return str(conn.execute('INSERT INTO project_relationships '
        '(org_id, source_project_id, target_project_id, relationship_type, evidence_refs) '
        "VALUES (%s, %s, %s, 'dependency', %s::jsonb) RETURNING id",
        (org, source, target, json.dumps(refs or []))).fetchone()['id'])


def impacts(conn, org, decision_id):
    return [dict(row) for row in conn.execute('SELECT * FROM decision_impacts WHERE org_id = %s AND decision_id = %s',
        (org, decision_id)).fetchall()]


def finding(conn, org, impact_id):
    return dict(conn.execute('SELECT * FROM portfolio_findings WHERE org_id = %s AND evidence_refs @> %s::jsonb',
                            (org, json.dumps([{'decision_impact_id': str(impact_id)}]))).fetchone())


def downstream(conn, org, decision_id, target):
    return next(row for row in impacts(conn, org, decision_id) if str(row['target_project_id']) == target
                and row['observation'] == 'needs_review')


def test_confirmed_chain_stops_at_five_connections_and_skips_cycles_and_upstream(pg_conn, org_id, member_id):
    a, b, _, tb, result = approved_change(pg_conn, org_id)
    original = downstream(pg_conn, org_id, result['decision_id'], b)
    original_finding = finding(pg_conn, org_id, original['id'])
    c, d, e, f, g, upstream = [project(pg_conn, org_id, name) for name in ('Portal', 'Rollout', 'Later', 'Training', 'Adoption', 'Upstream')]
    edges = [relationship(pg_conn, org_id, b, c), relationship(pg_conn, org_id, c, d),
             relationship(pg_conn, org_id, d, e), relationship(pg_conn, org_id, e, f),
             relationship(pg_conn, org_id, f, g)]
    relationship(pg_conn, org_id, c, b)
    relationship(pg_conn, org_id, b, a)
    relationship(pg_conn, org_id, upstream, a)
    refresh_decision_impacts(pg_conn, org_id)
    rows = impacts(pg_conn, org_id, result['decision_id'])
    assert len(rows) == 6  # original source plus B through F; no origin-cycle, G or upstream
    assert {str(r['target_project_id']) for r in rows} == {a, b, c, d, e, f}
    current_direct = downstream(pg_conn, org_id, result['decision_id'], b)
    assert current_direct['id'] == original['id'] and current_direct['artifact_key'] == original['artifact_key']
    assert finding(pg_conn, org_id, current_direct['id'])['id'] == original_finding['id']
    far = downstream(pg_conn, org_id, result['decision_id'], f)
    assert len(far['propagation_path']) == 5
    assert [s['target_project_id'] for s in far['propagation_path']] == [b, c, d, e, f]
    assert set(finding(pg_conn, org_id, far['id'])['affected_project_ids']) == {a, b, c, d, e, f}
    assert all({'kind': 'project_relationship', 'relationship_id': edge} in far['evidence_refs'] for edge in edges[:4])
    detail = AttentionView(pg_conn, org_id, member_id, only_projects=[f]).item('finding', str(finding(pg_conn, org_id, far['id'])['id']))
    assert detail['diffusion']['propagation_path'] == far['propagation_path']
    assert 'inference' in [kind for _, kind in detail['reasoning']]
    assert pg_conn.execute('SELECT due_date FROM tasks WHERE id = %s', (tb,)).fetchone()['due_date'] is None


@pytest.mark.parametrize('state', ['inferred', 'verified', 'rejected', 'unsupported'])
def test_each_intermediate_connection_requires_current_verified_support(pg_conn, org_id, state):
    _, b, _, tb, result = approved_change(pg_conn, org_id)
    c = project(pg_conn, org_id, 'Portal')
    tc = task(pg_conn, c, 'Open portal')
    did = pg_conn.execute('INSERT INTO task_dependencies (task_id, depends_on_task_id) VALUES (%s, %s) RETURNING id',
                         (tc, tb)).fetchone()['id']
    refresh_execution_graph(pg_conn, org_id)
    proposal = pg_conn.execute('SELECT scp.id FROM state_change_proposals scp JOIN execution_graph_relationships eg '
        "ON eg.id = scp.target_id AND scp.target_type = 'execution_relationship' "
        "WHERE eg.org_id = %s AND eg.source_project_id = %s AND eg.target_project_id = %s AND scp.status = 'open'",
        (org_id, b, c)).fetchone()
    if state in ('verified', 'unsupported'):
        accept_state_change_proposal(pg_conn, org_id, str(proposal['id']), reviewed_by='reviewer')
    elif state == 'rejected':
        review_state_change_proposal(pg_conn, str(proposal['id']), status='rejected', reviewed_by='reviewer')
    if state == 'unsupported':
        pg_conn.execute('DELETE FROM task_dependencies WHERE id = %s', (did,))
    refresh_decision_impacts(pg_conn, org_id)  # verifies support even between discovery cycles
    current = [r for r in impacts(pg_conn, org_id, result['decision_id']) if r['currently_observed']]
    assert (c in {str(r['target_project_id']) for r in current}) == (state == 'verified')


@pytest.mark.parametrize('status', ['dismissed', 'resolved'])
def test_alternate_shortest_path_preserves_review_and_disappeared_path_history(pg_conn, org_id, status):
    a, b, _, _, result = approved_change(pg_conn, org_id)
    c, d, end = [project(pg_conn, org_id, name) for name in ('Portal', 'Mobile', 'Rollout')]
    bc, ce = relationship(pg_conn, org_id, b, c), relationship(pg_conn, org_id, c, end)
    bd, de = relationship(pg_conn, org_id, b, d), relationship(pg_conn, org_id, d, end)
    refresh_decision_impacts(pg_conn, org_id)
    first = downstream(pg_conn, org_id, result['decision_id'], end)
    first_finding = finding(pg_conn, org_id, first['id'])
    assert set(first_finding['affected_project_ids']) == {a, b, c, d, end}
    assert all({'kind': 'project_relationship', 'relationship_id': eid} in first['evidence_refs'] for eid in (bc, ce, bd, de))
    pg_conn.execute('UPDATE portfolio_findings SET status = %s WHERE id = %s', (status, first_finding['id']))
    old_path = first['propagation_path']
    pg_conn.execute('UPDATE project_relationships SET active = false WHERE id = %s', (old_path[1]['relationship_id'],))
    refresh_decision_impacts(pg_conn, org_id)
    alternate = downstream(pg_conn, org_id, result['decision_id'], end)
    row = finding(pg_conn, org_id, alternate['id'])
    assert alternate['id'] == first['id'] and row['id'] == first_finding['id'] and row['status'] == status
    assert alternate['first_observed_at'] == first['first_observed_at'] and row['currently_supported']
    assert alternate['propagation_path'] != old_path
    assert all(ref in alternate['evidence_refs'] for ref in first['evidence_refs'])
    pg_conn.execute('UPDATE project_relationships SET active = false WHERE id = ANY(%s::uuid[])', ([ce, de],))
    refresh_decision_impacts(pg_conn, org_id)
    row = finding(pg_conn, org_id, first['id'])
    assert row['status'] == status and not row['currently_supported']
    pg_conn.execute('UPDATE project_relationships SET active = true WHERE id = ANY(%s::uuid[])', ([bc, ce, bd, de],))
    refresh_decision_impacts(pg_conn, org_id)
    assert finding(pg_conn, org_id, first['id'])['status'] == status


def test_private_intermediate_evidence_intersects_all_paths_and_remains_after_deletion(pg_conn, org_id, member_id):
    from pmo_agents.source_access import set_message_access
    owner = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('path-owner@example.com', 'x') RETURNING id").fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s)', (org_id, owner))
    _, b, _, _, result = approved_change(pg_conn, org_id)
    c, d, end = [project(pg_conn, org_id, name) for name in ('Portal', 'Mobile', 'Rollout')]
    private = message(pg_conn, org_id, 'Personal launch dependency', owner)
    secret = relationship(pg_conn, org_id, b, c, [{'message_id': private}])
    relationship(pg_conn, org_id, c, end)
    relationship(pg_conn, org_id, b, d)
    relationship(pg_conn, org_id, d, end)
    refresh_decision_impacts(pg_conn, org_id)
    item = finding(pg_conn, org_id, downstream(pg_conn, org_id, result['decision_id'], end)['id'])
    view = AttentionView(pg_conn, org_id, member_id, only_projects=[end])
    assert view.count() == 0 and view.item('finding', str(item['id'])) is None
    assert AttentionView(pg_conn, org_id, owner, only_projects=[end]).count() == 1
    # Removing a personal route cannot broaden the preserved item to other members.
    pg_conn.execute('DELETE FROM project_relationships WHERE id = %s', (secret,))
    refresh_decision_impacts(pg_conn, org_id)
    assert view.count() == 0
    current = finding(pg_conn, org_id, downstream(pg_conn, org_id, result['decision_id'], end)['id'])
    assert {'message_id': private} in current['evidence_refs']
    set_message_access(pg_conn, org_id, private, actor_user_id=owner, mode='revoked')
    assert AttentionView(pg_conn, org_id, owner, only_projects=[end]).count() == 0


def test_distinct_starting_connections_and_other_org_stay_independent(pg_conn, org_id):
    a, b, _, _, result = approved_change(pg_conn, org_id)
    c, end = [project(pg_conn, org_id, name) for name in ('Portal', 'Rollout')]
    relationship(pg_conn, org_id, a, c)
    relationship(pg_conn, org_id, b, end)
    relationship(pg_conn, org_id, c, end)
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()['id'])
    approved_change(pg_conn, other)
    before = pg_conn.execute('SELECT * FROM decision_impacts WHERE org_id = %s', (other,)).fetchall()
    refresh_decision_impacts(pg_conn, org_id)
    rows = [r for r in impacts(pg_conn, org_id, result['decision_id']) if str(r['target_project_id']) == end]
    assert len(rows) == 2 and len({r['artifact_key'] for r in rows}) == 2
    assert pg_conn.execute('SELECT * FROM decision_impacts WHERE org_id = %s', (other,)).fetchall() == before


def test_failed_transitive_impact_write_rolls_back_support_and_paths(pg_conn, org_id, monkeypatch):
    _, b, _, _, result = approved_change(pg_conn, org_id)
    c = project(pg_conn, org_id, 'Portal')
    relationship(pg_conn, org_id, b, c)
    before = impacts(pg_conn, org_id, result['decision_id'])
    from pmo_agents.portfolio_intelligence import decision_diffusion
    original = decision_diffusion.observe_impacts
    def invalid(*args):
        rows = original(*args)
        rows[-1]['target_project_id'] = '00000000-0000-0000-0000-000000000001'
        return rows
    monkeypatch.setattr(decision_diffusion, 'observe_impacts', invalid)
    with pytest.raises(ForeignKeyViolation):
        refresh_decision_impacts(pg_conn, org_id)
    assert impacts(pg_conn, org_id, result['decision_id']) == before


def test_exact_upstream_task_date_surfaces_downstream_customer_commitment_gap(pg_conn, org_id):
    a, b, ta, _, result = approved_change(pg_conn, org_id)
    source = message(pg_conn, org_id, 'Customer commitment is October 18, 2026.')
    claim_id = record_claim(
        pg_conn, org_id=org_id, project_id=b, subject_type='project', subject_id=b,
        predicate='committed_delivery_date', value='2026-10-18',
        evidence_refs=[{'source': 'gmail', 'message_id': source, 'excerpt': 'Customer commitment is October 18, 2026.'}],
    )
    assert claim_id

    refresh_decision_impacts(pg_conn, org_id)
    impact = next(
        row for row in impacts(pg_conn, org_id, result['decision_id'])
        if str(row['target_project_id']) == b and row['artifact_key'].startswith('relationship:')
    )
    assert impact['observation'] == 'divergent'
    assert impact['observed_value'] == '2026-10-18'
    assert 'after' in impact['explanation'] and 'customer commitment' in impact['explanation']
    assert {'kind': 'evidence_claim', 'claim_id': claim_id} in impact['evidence_refs']
    item = finding(pg_conn, org_id, impact['id'])
    assert item['severity'] == 'high'


def test_unrelated_upstream_task_does_not_overstate_downstream_commitment_gap(pg_conn, org_id):
    a, b, _, _, result = approved_change(pg_conn, org_id)
    unrelated = task(pg_conn, a, 'Unrelated task')
    pid = pg_conn.execute(
        "INSERT INTO state_change_proposals (org_id, project_id, target_type, target_id, field_name, "
        "proposed_value, current_value, rationale) VALUES (%s, %s, 'task', %s, 'due_date', "
        "%s::jsonb, %s::jsonb, 'Move unrelated work') RETURNING id",
        (org_id, a, unrelated, json.dumps('2026-10-25'), json.dumps(None)),
    ).fetchone()['id']
    accept_state_change_proposal(pg_conn, org_id, str(pid), reviewed_by='reviewer')
    decision = pg_conn.execute(
        "SELECT id FROM decision_records WHERE org_id = %s AND decision_key = %s",
        (org_id, f'applied:{pid}'),
    ).fetchone()
    source = message(pg_conn, org_id, 'Customer commitment is October 18, 2026.')
    record_claim(
        pg_conn, org_id=org_id, project_id=b, subject_type='project', subject_id=b,
        predicate='committed_delivery_date', value='2026-10-18',
        evidence_refs=[{'source': 'gmail', 'message_id': source}],
    )
    refresh_decision_impacts(pg_conn, org_id)
    impact = downstream(pg_conn, org_id, str(decision['id']), b)
    assert impact['observation'] == 'needs_review'



def test_exact_upstream_task_date_after_dependent_task_due_date_is_divergent(pg_conn, org_id):
    a, b, ta, tb, result = approved_change(pg_conn, org_id)
    pg_conn.execute("UPDATE tasks SET due_date = %s WHERE id = %s", ("2026-10-18", tb))

    refresh_decision_impacts(pg_conn, org_id)

    impact = next(
        row for row in impacts(pg_conn, org_id, result['decision_id'])
        if str(row['target_project_id']) == b and row['artifact_key'].startswith('relationship:')
    )
    assert impact['observation'] == 'divergent'
    assert impact['observed_value'] == '2026-10-18'
    assert 'dependent task' in impact['explanation']
    assert any(
        ref.get('kind') == 'task_schedule' and ref.get('task_id') == tb
        for ref in impact['evidence_refs']
    )
    assert finding(pg_conn, org_id, impact['id'])['severity'] == 'high'


def test_other_downstream_task_date_does_not_create_dependency_sequence_gap(pg_conn, org_id):
    a, b, _, _, result = approved_change(pg_conn, org_id)
    unrelated = task(pg_conn, b, 'Unrelated downstream task')
    pg_conn.execute("UPDATE tasks SET due_date = %s WHERE id = %s", ("2026-10-10", unrelated))

    refresh_decision_impacts(pg_conn, org_id)

    impact = downstream(pg_conn, org_id, result['decision_id'], b)
    assert impact['observation'] == 'needs_review'



def test_private_dependent_due_date_source_restricts_sequence_conflict(pg_conn, org_id, member_id):
    a, b, ta, tb, result = approved_change(pg_conn, org_id)
    owner = str(pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('sequence-owner@example.com', 'x') RETURNING id"
    ).fetchone()['id'])
    pg_conn.execute(
        'INSERT INTO user_orgs (org_id, user_id, can_access_portfolio) VALUES (%s, %s, true)',
        (org_id, owner),
    )
    private = message(pg_conn, org_id, 'Dependent task must finish October 18.', owner)
    record_task_source(
        pg_conn, tb, 'gmail', 'Private downstream due date',
        inbox_message_id=private, fields=['due_date'],
    )
    pg_conn.execute("UPDATE tasks SET due_date = %s WHERE id = %s", ("2026-10-18", tb))

    # New source evidence changes the graph snapshot, so the old confirmed relationship cannot
    # silently inherit it. A fresh review is required before strong propagation resumes.
    assert refresh_execution_graph(pg_conn, org_id) == 1
    fresh = pg_conn.execute(
        """SELECT scp.id
           FROM state_change_proposals scp
           JOIN execution_graph_relationships eg ON eg.id = scp.target_id AND eg.org_id = scp.org_id
           WHERE scp.org_id = %s AND scp.target_type = 'execution_relationship'
             AND scp.status = 'open' AND eg.source_project_id = %s AND eg.target_project_id = %s
           ORDER BY scp.created_at DESC, scp.id DESC LIMIT 1""",
        (org_id, a, b),
    ).fetchone()
    assert fresh is not None
    accept_state_change_proposal(
        pg_conn, org_id, str(fresh['id']), reviewed_by='sequence-owner@example.com'
    )

    refresh_decision_impacts(pg_conn, org_id)
    impact = next(
        row for row in impacts(pg_conn, org_id, result['decision_id'])
        if row['currently_observed']
        and str(row['target_project_id']) == b
        and row['artifact_key'].startswith('relationship:')
        and row['observation'] == 'divergent'
    )
    item = finding(pg_conn, org_id, impact['id'])
    assert {'kind': 'task_source', 'task_id': tb, 'source': 'gmail',
            'excerpt': 'Private downstream due date', 'message_id': private} in impact['evidence_refs']
    assert AttentionView(pg_conn, org_id, member_id).item('finding', str(item['id'])) is None
    assert AttentionView(pg_conn, org_id, owner).item('finding', str(item['id'])) is not None


def test_orphaned_personal_due_date_source_does_not_create_sequence_conflict(pg_conn, org_id):
    a, b, _, tb, result = approved_change(pg_conn, org_id)
    pg_conn.execute(
        """INSERT INTO task_sources (task_id, source, source_key, label, fields)
           VALUES (%s, 'gmail', 'deleted-private-due-date', 'Deleted private source', '["due_date"]'::jsonb)""",
        (tb,),
    )
    pg_conn.execute("UPDATE tasks SET due_date = %s WHERE id = %s", ("2026-10-18", tb))

    refresh_decision_impacts(pg_conn, org_id)
    current = [
        row for row in impacts(pg_conn, org_id, result['decision_id'])
        if row['currently_observed'] and str(row['target_project_id']) == b
        and row['artifact_key'].startswith('relationship:')
    ]
    assert current == []
    previous = [
        row for row in impacts(pg_conn, org_id, result['decision_id'])
        if str(row['target_project_id']) == b and row['artifact_key'].startswith('relationship:')
    ]
    assert previous and all(not row['currently_observed'] for row in previous)
    assert 'Deleted private source' not in str(previous)
