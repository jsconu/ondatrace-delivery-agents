"""A follow-through item says what its source shows in plain words, and refuses to draw a conclusion from a reading whose
tool has stopped updating (the three cases in docs/implementation/claude-experience-and-pcc-pilot-plan.md, Step 2)."""
import json
from datetime import datetime, timedelta, timezone

from pmo_agents.portfolio_intelligence.decision_diffusion import refresh_decision_impacts
from pmo_agents.portfolio_intelligence.follow_through_reading import plain as _plain
from tests.test_decision_diffusion import approved_change


def _connect_source(conn, org_id, project_id, task_id, *, failing: bool, automation: bool = True):
    """Tie the task's reading to a project connection with a good check eight days ago and, optionally, failures since."""
    conn.execute('UPDATE orgs SET automation_enabled = %s WHERE id = %s', (automation, org_id))
    connector = str(conn.execute(
        "INSERT INTO org_connectors (org_id, project_id, connector_type, category, enabled) "
        "VALUES (%s, %s, 'jira_cloud_ppm', 'ppm', true) RETURNING id", (org_id, project_id)).fetchone()['id'])
    now = datetime.now(timezone.utc)
    runs = [(now - timedelta(days=8), 'succeeded', None)]
    runs += [(now - timedelta(hours=h), 'failed', '401 token expired') for h in (30, 3)] if failing else [
        (now - timedelta(minutes=5), 'succeeded', None)]
    for finished, status, error in runs:
        conn.execute("INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, error) "
                     "VALUES ('connector_sync', %s, %s, %s, %s, %s, %s)",
                     (connector, org_id, status, finished - timedelta(seconds=5), finished, error))
    conn.execute('UPDATE task_sources SET external_source = %s WHERE task_id = %s', (connector, task_id))
    return now - timedelta(days=8)


def _finding(conn, org_id):
    return conn.execute("SELECT * FROM portfolio_findings WHERE org_id = %s AND finding_type = 'outcome_follow_up'",
                        (org_id,)).fetchone()


def test_a_mismatch_from_a_failing_tool_draws_no_conclusion(pg_conn, org_id):
    a, _, task_id, _, _ = approved_change(pg_conn, org_id, confirm=False)
    last_good = _connect_source(pg_conn, org_id, a, task_id, failing=True)
    refresh_decision_impacts(pg_conn, org_id)
    finding = _finding(pg_conn, org_id)
    assert finding['status'] == 'open'
    assert finding['headline'] == "Can't check API-1: Jira is out of date"
    assert finding['explanation'] == (
        f"The approved date is {_plain('2026-10-20')}. Jira last showed {_plain('2026-10-01')} for API-1, on {_plain(last_good)}. "
        "Jira has not been read since then, so the current date is unknown.")
    assert 'check the current date in Jira before updating the plan' in finding['suggested_action']
    observation = pg_conn.execute('SELECT observation FROM decision_impacts WHERE org_id = %s', (org_id,)).fetchone()
    assert observation['observation'] == 'divergent'   # the stored observation is unchanged; only what it supports


def test_a_tool_that_is_switched_off_counts_as_out_of_date(pg_conn, org_id):
    a, _, task_id, _, _ = approved_change(pg_conn, org_id, confirm=False)
    _connect_source(pg_conn, org_id, a, task_id, failing=False, automation=False)
    refresh_decision_impacts(pg_conn, org_id)
    assert _finding(pg_conn, org_id)['headline'].startswith("Can't check API-1")


def test_a_current_mismatch_names_both_dates(pg_conn, org_id):
    a, _, task_id, _, _ = approved_change(pg_conn, org_id, confirm=False)
    _connect_source(pg_conn, org_id, a, task_id, failing=False)
    refresh_decision_impacts(pg_conn, org_id)
    finding = _finding(pg_conn, org_id)
    assert finding['headline'] == 'API-1 · Oct 1, 2026 in Jira · Awaiting confirmation'
    assert finding['explanation'] == f"The approved date is {_plain('2026-10-20')}. Jira still shows {_plain('2026-10-01')} for API-1."


def test_matching_dates_say_what_is_still_unverified(pg_conn, org_id):
    _, _, task_id, _, _ = approved_change(pg_conn, org_id, confirm=False)
    pg_conn.execute('UPDATE task_sources SET observed_values = %s::jsonb WHERE task_id = %s',
                    (json.dumps({'due_date': '2026-10-20'}), task_id))
    refresh_decision_impacts(pg_conn, org_id)
    finding = _finding(pg_conn, org_id)
    assert finding['explanation'] == (f"Jira already shows the approved date, {_plain('2026-10-20')}, for API-1. "
                                      "Nothing here shows whether the work itself is done.")


