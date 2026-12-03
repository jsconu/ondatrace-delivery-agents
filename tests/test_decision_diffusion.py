from datetime import date
import pytest

from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.portfolio_intelligence.decision_diffusion import refresh_decision_impacts
from pmo_agents.portfolio_intelligence.claims import record_claim
from pmo_agents.portfolio_intelligence.execution_graph import refresh_execution_graph
from pmo_agents.schedule.sources import record_task_source
from pmo_agents.state_change_execution import accept_state_change_proposal
from pmo_agents.state_change_proposals import create_state_change_proposal
from tests.test_execution_graph import dependency, proposal
from tests.test_semantic_claims import message


def approved_change(conn, org, *, confirm=True, owner=None):
    a, b, ta, tb, _ = dependency(conn, org)
    record_task_source(conn, ta, 'jira', 'API-1', external_source='test', external_id='API-1', fields=['due_date'],
                       observed_values={'due_date': '2026-10-01'}, url='https://example.atlassian.net/browse/API-1')
    conn.execute('UPDATE tasks SET due_date = %s WHERE id = %s', (date(2026, 10, 1), ta))
    mid = message(conn, org, 'Move delivery to October 20, 2026.', owner)
    pid = create_state_change_proposal(conn, org_id=org, project_id=a, target_type='task', target_id=ta,
                                      field_name='due_date', current_value='2026-10-01', proposed_value='2026-10-20',
                                      rationale='Approved delivery change', evidence_refs=[{'message_id': mid}])
    result = accept_state_change_proposal(conn, org, pid, reviewed_by='reviewer')
    if confirm:
        # Confirm the connection with the current source evidence. A new personal task source
        # intentionally invalidates an older graph snapshot until separately reviewed.
        refresh_execution_graph(conn, org)
        accept_state_change_proposal(conn, org, str(proposal(conn, org)['id']), reviewed_by='reviewer')
    result['decision_id'] = str(conn.execute('SELECT id FROM decision_records WHERE org_id = %s AND decision_key = %s',
                                           (org, f'applied:{pid}')).fetchone()['id'])
    return a, b, ta, tb, result


def test_applied_decision_tracks_source_divergence_and_confirmed_downstream_review(pg_conn, org_id, member_id):
    a, b, ta, tb, result = approved_change(pg_conn, org_id)
    decision = pg_conn.execute('SELECT * FROM decision_records WHERE id = %s', (result['decision_id'],)).fetchone()
    assert decision['applied_change']['value'] == '2026-10-20' and decision['actor'] == 'reviewer'
    rows = pg_conn.execute('SELECT * FROM decision_impacts WHERE org_id = %s ORDER BY artifact_key', (org_id,)).fetchall()
    assert len(rows) == 2 and {r['observation'] for r in rows} == {'divergent', 'needs_review'}
    assert refresh_decision_impacts(pg_conn, org_id) == 2
    assert pg_conn.execute('SELECT count(*) AS n FROM decision_impacts WHERE org_id = %s', (org_id,)).fetchone()['n'] == 2
    assert pg_conn.execute('SELECT due_date FROM tasks WHERE id = %s', (tb,)).fetchone()['due_date'] is None
    items = AttentionView(pg_conn, org_id, member_id).queue()
    assert len(items) == 2
    assert 'https://example.atlassian.net/browse/API-1' in str([AttentionView(pg_conn, org_id, member_id).item('finding', str(i['id'])) for i in items])


def test_unconfirmed_relationship_does_not_propagate(pg_conn, org_id):
    approved_change(pg_conn, org_id, confirm=False)
    rows = pg_conn.execute('SELECT * FROM decision_impacts WHERE org_id = %s', (org_id,)).fetchall()
    assert len(rows) == 1 and rows[0]['artifact_key'].startswith('source:')


def test_matching_source_does_not_silently_resolve_or_reopen_human_review(pg_conn, org_id):
    _, _, ta, _, _ = approved_change(pg_conn, org_id, confirm=False)
    record_task_source(pg_conn, ta, 'jira', 'API-1', external_id='API-1', fields=['due_date'], observed_values={'due_date': '2026-10-20'})
    refresh_decision_impacts(pg_conn, org_id)
    assert pg_conn.execute('SELECT observation FROM decision_impacts WHERE org_id = %s', (org_id,)).fetchone()['observation'] == 'matches'
    assert pg_conn.execute('SELECT status FROM portfolio_findings WHERE org_id = %s', (org_id,)).fetchone()['status'] == 'open'
    pg_conn.execute("UPDATE portfolio_findings SET status = 'dismissed' WHERE org_id = %s", (org_id,))
    refresh_decision_impacts(pg_conn, org_id)
    assert pg_conn.execute('SELECT status FROM portfolio_findings WHERE org_id = %s', (org_id,)).fetchone()['status'] == 'dismissed'


def test_source_disappearance_and_supersession_preserve_history(pg_conn, org_id):
    a, _, ta, _, result = approved_change(pg_conn, org_id, confirm=False)
    pid = create_state_change_proposal(pg_conn, org_id=org_id, project_id=a, target_type='task', target_id=ta,
                                      field_name='due_date', current_value='2026-10-20', proposed_value='2026-10-22', rationale='Revised')
    accept_state_change_proposal(pg_conn, org_id, pid, reviewed_by='reviewer')
    assert pg_conn.execute('SELECT status FROM decision_records WHERE id = %s', (result['decision_id'],)).fetchone()['status'] == 'superseded'
    pg_conn.execute('DELETE FROM task_sources WHERE task_id = %s', (ta,))
    refresh_decision_impacts(pg_conn, org_id)
    rows = pg_conn.execute('SELECT * FROM portfolio_findings WHERE org_id = %s', (org_id,)).fetchall()
    assert len(rows) == 2 and all(r['status'] == 'open' and not r['currently_supported'] for r in rows)


def test_personal_decision_evidence_restricts_every_affected_place(pg_conn, org_id, member_id):
    owner = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('diffusion@example.com', 'x') RETURNING id").fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s)', (org_id, owner))
    approved_change(pg_conn, org_id, owner=owner)
    assert AttentionView(pg_conn, org_id, member_id).count() == 0
    assert AttentionView(pg_conn, org_id, owner).count() == 2


def test_failed_audit_rolls_back_task_change(pg_conn, org_id, monkeypatch):
    from tests.test_execution_graph import project, task
    a = project(pg_conn, org_id, 'API')
    ta = task(pg_conn, a, 'Ship')
    pid = create_state_change_proposal(pg_conn, org_id=org_id, project_id=a, target_type='task', target_id=ta,
                                      field_name='status', current_value='in_progress', proposed_value='done', rationale='Done')
    def fail(*args, **kwargs):
        raise RuntimeError('audit failure')
    monkeypatch.setattr('pmo_agents.decisions.create_decision', fail)
    with pytest.raises(RuntimeError):
        accept_state_change_proposal(pg_conn, org_id, pid, reviewed_by='reviewer')
    assert pg_conn.execute('SELECT status FROM tasks WHERE id = %s', (ta,)).fetchone()['status'] == 'in_progress'



def test_approved_project_target_date_tracks_source_claim_follow_through(pg_conn, org_id, member_id):
    from tests.test_execution_graph import project

    pid = project(pg_conn, org_id, 'Customer Launch')
    pg_conn.execute(
        "UPDATE projects SET target_completion_date = '2026-10-15' WHERE id = %s",
        (pid,),
    )
    old_message = message(pg_conn, org_id, 'The committed project target is October 15, 2026.')
    old_claim = record_claim(
        pg_conn, org_id=org_id, project_id=pid, subject_type='project', subject_id=pid,
        predicate='target_completion_date', value='October 15, 2026',
        evidence_refs=[{'message_id': old_message, 'excerpt': 'The committed project target is October 15, 2026.'}],
    )
    assert old_claim

    new_message = message(pg_conn, org_id, 'Move the project target to October 29, 2026.')
    proposal_id = create_state_change_proposal(
        pg_conn, org_id=org_id, project_id=pid, target_type='project',
        field_name='target_completion_date', current_value='2026-10-15',
        proposed_value='2026-10-29', rationale='Approved go-live move',
        evidence_refs=[{'message_id': new_message, 'excerpt': 'Move the project target to October 29, 2026.'}],
    )
    result = accept_state_change_proposal(pg_conn, org_id, proposal_id, reviewed_by='reviewer')
    assert result['applied'] is True
    assert pg_conn.execute(
        "SELECT target_completion_date FROM projects WHERE id = %s", (pid,)
    ).fetchone()['target_completion_date'] == '2026-10-29'

    decision = pg_conn.execute(
        "SELECT * FROM decision_records WHERE org_id = %s AND decision_key = %s",
        (org_id, f'applied:{proposal_id}'),
    ).fetchone()
    assert decision['applied_change'] == {
        'target_type': 'project', 'target_id': pid, 'field': 'target_completion_date',
        'previous_value': '2026-10-15', 'value': '2026-10-29',
    }
    impacts = pg_conn.execute(
        "SELECT * FROM decision_impacts WHERE decision_id = %s", (decision['id'],)
    ).fetchall()
    assert len(impacts) == 1
    assert impacts[0]['artifact_key'] == f'claim:{old_claim}'
    assert impacts[0]['observation'] == 'divergent'
    assert impacts[0]['observed_value'] == '2026-10-15'
    # The headline names the project and the source in words, not a raw source key.
    assert impacts[0]['label'].startswith('the Customer Launch date in ')
    assert '_' not in impacts[0]['label']

    updated_source = message(pg_conn, org_id, 'The project target is October 29, 2026.')
    new_claim = record_claim(
        pg_conn, org_id=org_id, project_id=pid, subject_type='project', subject_id=pid,
        predicate='target_completion_date', value='October 29, 2026',
        evidence_refs=[{'message_id': updated_source, 'excerpt': 'The project target is October 29, 2026.'}],
    )
    refresh_decision_impacts(pg_conn, org_id)
    states = {
        r['artifact_key']: r['observation']
        for r in pg_conn.execute(
            "SELECT artifact_key, observation FROM decision_impacts WHERE decision_id = %s",
            (decision['id'],),
        ).fetchall()
    }
    assert states[f'claim:{old_claim}'] == 'divergent'
    assert states[f'claim:{new_claim}'] == 'matches'
    assert AttentionView(pg_conn, org_id, member_id).count() == 2


def test_project_target_date_proposal_fails_stale_without_decision(pg_conn, org_id):
    from pmo_agents.state_change_execution import StaleProposalError
    from tests.test_execution_graph import project

    pid = project(pg_conn, org_id, 'Launch')
    pg_conn.execute("UPDATE projects SET target_completion_date = '2026-10-15' WHERE id = %s", (pid,))
    proposal_id = create_state_change_proposal(
        pg_conn, org_id=org_id, project_id=pid, target_type='project',
        field_name='target_completion_date', current_value='2026-10-15',
        proposed_value='2026-10-29', rationale='Move it',
    )
    pg_conn.execute("UPDATE projects SET target_completion_date = '2026-10-22' WHERE id = %s", (pid,))

    with pytest.raises(StaleProposalError):
        accept_state_change_proposal(pg_conn, org_id, proposal_id, reviewed_by='reviewer')

    assert pg_conn.execute(
        "SELECT target_completion_date FROM projects WHERE id = %s", (pid,)
    ).fetchone()['target_completion_date'] == '2026-10-22'
    assert pg_conn.execute(
        "SELECT status FROM state_change_proposals WHERE id = %s", (proposal_id,)
    ).fetchone()['status'] == 'open'
    assert not pg_conn.execute(
        "SELECT 1 FROM decision_records WHERE org_id = %s AND decision_key = %s",
        (org_id, f'applied:{proposal_id}'),
    ).fetchone()


def test_later_project_target_date_decision_supersedes_prior_one(pg_conn, org_id):
    from tests.test_execution_graph import project

    pid = project(pg_conn, org_id, 'Launch')
    pg_conn.execute("UPDATE projects SET target_completion_date = '2026-10-15' WHERE id = %s", (pid,))

    ids = []
    for current, proposed in [('2026-10-15', '2026-10-22'), ('2026-10-22', '2026-10-29')]:
        proposal_id = create_state_change_proposal(
            pg_conn, org_id=org_id, project_id=pid, target_type='project',
            field_name='target_completion_date', current_value=current,
            proposed_value=proposed, rationale='Approved date change',
        )
        accept_state_change_proposal(pg_conn, org_id, proposal_id, reviewed_by='reviewer')
        ids.append(str(pg_conn.execute(
            "SELECT id FROM decision_records WHERE org_id = %s AND decision_key = %s",
            (org_id, f'applied:{proposal_id}'),
        ).fetchone()['id']))

    rows = pg_conn.execute(
        "SELECT id, status, supersedes_id FROM decision_records WHERE id = ANY(%s::uuid[]) ORDER BY created_at",
        (ids,),
    ).fetchall()
    by_id = {str(r['id']): r for r in rows}
    assert by_id[ids[0]]['status'] == 'superseded'
    assert by_id[ids[1]]['status'] == 'active'
    assert str(by_id[ids[1]]['supersedes_id']) == ids[0]
