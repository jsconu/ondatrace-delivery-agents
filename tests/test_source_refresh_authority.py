from datetime import date
from types import SimpleNamespace

import pytest

from pmo_agents.connectors.base import ExternalTask
from pmo_agents.connectors.tools import upsert_task_from_external
from pmo_agents.portfolio_intelligence.decision_diffusion import refresh_decision_impacts
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.project_import.tools import upsert_task_from_import
from pmo_agents.schedule.tools import create_task
from pmo_agents.task_update_agent.tools import apply_pending_task_update, fetch_native_tasks, suggest_task_update
from pmo_agents.state_change_execution import accept_state_change_proposal
from pmo_agents.state_change_proposals import create_state_change_proposal, review_state_change_proposal
from tests.test_execution_graph import project


def approve(conn, org, project_id, task_id, field, before, after):
    proposal_id = create_state_change_proposal(
        conn, org_id=org, project_id=project_id, target_type='task', target_id=task_id,
        field_name=field, current_value=before, proposed_value=after, rationale='Reviewed commitment',
    )
    accept_state_change_proposal(conn, org, proposal_id, reviewed_by='reviewer')
    return proposal_id


def imported(conn, project_id, kind, *, title='Ship', due=date(2026, 10, 1), status='in_progress'):
    if kind == 'file':
        return upsert_task_from_import(conn, project_id, dict(external_id='API-1', title=title,
            owner='Source owner', status=status, due_date=due), 'Plan export')
    return upsert_task_from_external(conn, project_id, 'test',
        ExternalTask('API-1', title, 'Source owner', status, due_date=due), status)


@pytest.mark.parametrize('kind', ['connector', 'file'])
def test_refresh_preserves_approved_date_and_records_actual_source_values(pg_conn, org_id, kind):
    pid = project(pg_conn, org_id, 'API')
    tid, created = imported(pg_conn, pid, kind)
    assert created
    approve(pg_conn, org_id, pid, tid, 'due_date', '2026-10-01', '2026-10-20')
    refreshed, created = imported(pg_conn, pid, kind, title='Ship API', status='blocked')
    assert refreshed == tid and not created
    task = pg_conn.execute('SELECT * FROM tasks WHERE id = %s', (tid,)).fetchone()
    assert task['due_date'] == date(2026, 10, 20)
    assert task['title'] == 'Ship API' and task['status'] == 'blocked'
    refresh_decision_impacts(pg_conn, org_id)
    impact = pg_conn.execute('SELECT * FROM decision_impacts WHERE org_id = %s', (org_id,)).fetchone()
    assert impact['observation'] == 'divergent' and impact['observed_value'] == '2026-10-01'
    assert impact['expected_value'] == '2026-10-20'
    imported(pg_conn, pid, kind, due=date(2026, 10, 20))
    refresh_decision_impacts(pg_conn, org_id)
    assert pg_conn.execute('SELECT observation FROM decision_impacts WHERE id = %s', (impact['id'],)).fetchone()['observation'] == 'matches'
    assert pg_conn.execute('SELECT status FROM portfolio_findings WHERE org_id = %s', (org_id,)).fetchone()['status'] == 'open'


def test_later_approval_supersedes_and_null_is_an_approved_value(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'API')
    tid, _ = imported(pg_conn, pid, 'connector')
    first = approve(pg_conn, org_id, pid, tid, 'due_date', '2026-10-01', '2026-10-20')
    approve(pg_conn, org_id, pid, tid, 'due_date', '2026-10-20', None)
    imported(pg_conn, pid, 'connector', due=date(2026, 11, 1))
    assert pg_conn.execute('SELECT due_date FROM tasks WHERE id = %s', (tid,)).fetchone()['due_date'] is None
    assert pg_conn.execute('SELECT status FROM decision_records WHERE decision_key = %s', (f'applied:{first}',)).fetchone()['status'] == 'superseded'
    refresh_decision_impacts(pg_conn, org_id)
    active = pg_conn.execute('SELECT di.* FROM decision_impacts di JOIN decision_records d ON d.id = di.decision_id '
                             "WHERE di.org_id = %s AND d.status = 'active'", (org_id,)).fetchone()
    assert active['expected_value'] is None and active['observed_value'] == '2026-11-01'


def test_adoption_keeps_approval_without_logging_a_source_overwrite(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'API')
    tid = create_task(pg_conn, pid, 'Ship', due_date=date(2026, 10, 1), only_in_ondatrace=True)
    approve(pg_conn, org_id, pid, tid, 'due_date', '2026-10-01', '2026-10-20')
    adopted, created = imported(pg_conn, pid, 'connector')
    assert adopted == tid and not created
    task = pg_conn.execute('SELECT * FROM tasks WHERE id = %s', (tid,)).fetchone()
    assert task['external_id'] == 'API-1' and not task['only_in_ondatrace']
    assert task['due_date'] == date(2026, 10, 20)
    assert not pg_conn.execute("SELECT 1 FROM task_update_log WHERE task_id = %s AND field = 'due_date' AND status = 'auto_applied'", (tid,)).fetchone()
    refresh_decision_impacts(pg_conn, org_id)
    assert pg_conn.execute('SELECT observation FROM decision_impacts WHERE org_id = %s', (org_id,)).fetchone()['observation'] == 'divergent'


def test_unapproved_or_rejected_proposal_does_not_freeze_source_refresh(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'API')
    tid, _ = imported(pg_conn, pid, 'connector')
    proposal_id = create_state_change_proposal(pg_conn, org_id=org_id, project_id=pid,
        target_type='task', target_id=tid, field_name='due_date', current_value='2026-10-01',
        proposed_value='2026-10-20', confidence=1.0, rationale='Hypothesis')
    imported(pg_conn, pid, 'connector', due=date(2026, 10, 2))
    assert pg_conn.execute('SELECT due_date FROM tasks WHERE id = %s', (tid,)).fetchone()['due_date'] == date(2026, 10, 2)
    review_state_change_proposal(pg_conn, proposal_id, status='rejected', reviewed_by='reviewer')
    imported(pg_conn, pid, 'connector', due=date(2026, 10, 3))
    assert pg_conn.execute('SELECT due_date FROM tasks WHERE id = %s', (tid,)).fetchone()['due_date'] == date(2026, 10, 3)


def legacy_suggestion(conn, pid, tid, new_value, mode='coaching'):
    ctx = SimpleNamespace(project_id=pid, operating_mode=mode, applied_count=0, suggested_count=0,
                          native_tasks_by_id={str(t['id']): t for t in fetch_native_tasks(conn, pid)})
    return suggest_task_update(conn, ctx, tid, 'due_date', new_value, 'Reviewed date change')


@pytest.mark.parametrize('kind', ['connector', 'file'])
def test_older_task_review_records_decision_and_survives_adoption(pg_conn, org_id, member_id, kind):
    pid = project(pg_conn, org_id, 'API')
    tid = create_task(pg_conn, pid, 'Ship', due_date=date(2026, 10, 1), only_in_ondatrace=True)
    pending = legacy_suggestion(pg_conn, pid, tid, '2026-10-20')
    assert apply_pending_task_update(pg_conn, pid, pending['log_id'], 'Reviewer') == {'applied': True}
    decision = pg_conn.execute('SELECT * FROM decision_records WHERE org_id = %s', (org_id,)).fetchone()
    assert decision['actor'] == 'Reviewer' and decision['applied_change']['value'] == '2026-10-20'
    assert decision['linked_change_proposal_ids'] == []
    assert decision['evidence_refs'][0]['task_update_log_id'] == pending['log_id']
    detail = AttentionView(pg_conn, org_id, member_id).item('decision', str(decision['id']))
    assert detail['kind'] == 'recorded_decision' and not detail['decision_needed']
    assert detail['applied_change']['previous_value'] == '2026-10-01' and detail['applied_change']['value'] == '2026-10-20'
    assert imported(pg_conn, pid, kind) == (tid, False)
    assert pg_conn.execute('SELECT due_date FROM tasks WHERE id = %s', (tid,)).fetchone()['due_date'] == date(2026, 10, 20)
    refresh_decision_impacts(pg_conn, org_id)
    assert pg_conn.execute('SELECT observation FROM decision_impacts WHERE org_id = %s', (org_id,)).fetchone()['observation'] == 'divergent'
    approve(pg_conn, org_id, pid, tid, 'due_date', '2026-10-20', '2026-10-22')
    imported(pg_conn, pid, kind)
    assert pg_conn.execute('SELECT due_date FROM tasks WHERE id = %s', (tid,)).fetchone()['due_date'] == date(2026, 10, 22)
    assert pg_conn.execute('SELECT status FROM decision_records WHERE id = %s', (decision['id'],)).fetchone()['status'] == 'superseded'


def test_older_review_audit_failure_rolls_back_approval(pg_conn, org_id, monkeypatch):
    pid = project(pg_conn, org_id, 'API')
    tid = create_task(pg_conn, pid, 'Ship', due_date=date(2026, 10, 1))
    pending = legacy_suggestion(pg_conn, pid, tid, '2026-10-20')
    def fail(*args, **kwargs):
        raise RuntimeError('audit failed')
    monkeypatch.setattr('pmo_agents.decisions.create_decision', fail)
    with pytest.raises(RuntimeError):
        apply_pending_task_update(pg_conn, pid, pending['log_id'], 'Reviewer')
    assert pg_conn.execute('SELECT due_date FROM tasks WHERE id = %s', (tid,)).fetchone()['due_date'] == date(2026, 10, 1)
    assert pg_conn.execute('SELECT status FROM task_update_log WHERE id = %s', (pending['log_id'],)).fetchone()['status'] == 'pending'
    assert not pg_conn.execute('SELECT 1 FROM decision_records WHERE org_id = %s', (org_id,)).fetchone()


def test_automatic_suggestion_cannot_replace_approved_decision(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'API')
    tid = create_task(pg_conn, pid, 'Ship', due_date=date(2026, 10, 1))
    approve(pg_conn, org_id, pid, tid, 'due_date', '2026-10-01', '2026-10-20')
    result = legacy_suggestion(pg_conn, pid, tid, '2026-10-22', mode='autonomous')
    assert result['suggested'] and 'approved decision' in result['policy_reason']
    assert pg_conn.execute('SELECT due_date FROM tasks WHERE id = %s', (tid,)).fetchone()['due_date'] == date(2026, 10, 20)
    assert apply_pending_task_update(pg_conn, pid, result['log_id'], 'Reviewer')['applied']
    assert pg_conn.execute('SELECT due_date FROM tasks WHERE id = %s', (tid,)).fetchone()['due_date'] == date(2026, 10, 22)


def test_task_adopted_after_agent_read_cannot_be_changed_by_stale_native_context(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'API')
    tid = create_task(pg_conn, pid, 'Ship', due_date=date(2026, 10, 1))
    ctx = SimpleNamespace(project_id=pid, operating_mode='autonomous', applied_count=0, suggested_count=0,
        native_tasks_by_id={str(t['id']): t for t in fetch_native_tasks(pg_conn, pid)})
    imported(pg_conn, pid, 'connector')
    result = suggest_task_update(pg_conn, ctx, tid, 'due_date', '2026-10-22', 'Stale native snapshot')
    assert 'error' in result
    assert pg_conn.execute('SELECT due_date FROM tasks WHERE id = %s', (tid,)).fetchone()['due_date'] == date(2026, 10, 1)
