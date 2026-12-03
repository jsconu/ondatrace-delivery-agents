import pytest

from pmo_agents.entitlements import grant_entitlement
from pmo_agents.operating_mode import set_operating_mode
from pmo_agents.task_update_agent.agent import run_task_update_scan
from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result
from tests.fixtures.status_fixtures import seed_task, seed_task_update


@pytest.fixture()
def task_update_entitled_org_id(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "task_updates")
    return org_id


def _create_project(conn, org_id):
    row = conn.execute(
        "INSERT INTO projects (org_id, project_name, status) VALUES (%s, %s, 'finalized') RETURNING id",
        (org_id, "Test Project"),
    ).fetchone()
    return str(row["id"])


def test_model_proposed_status_change_applies_in_autonomous_mode(pg_conn, task_update_entitled_org_id):
    project_id = _create_project(pg_conn, task_update_entitled_org_id)
    task_id = seed_task(pg_conn, project_id, "Ship widget", status="in_progress")
    seed_task_update(pg_conn, task_id, "Deployed to production, closing this out.")

    llm = FakeLLMClient([
        tool_call_result([
            ("c1", "suggest_task_update", {
                "task_id": task_id, "field": "status", "new_value": "done",
                "rationale": "Task update says it was deployed and closed out.",
            }),
        ]),
        text_result("Reviewed all tasks."),
    ])
    result = run_task_update_scan(pg_conn, task_update_entitled_org_id, project_id, llm_client=llm)

    assert result["applied_count"] == 1
    row = pg_conn.execute("SELECT status FROM tasks WHERE id = %s", (task_id,)).fetchone()
    assert row["status"] == "done"


def test_model_proposed_status_change_queues_in_coaching_mode(pg_conn, task_update_entitled_org_id):
    project_id = _create_project(pg_conn, task_update_entitled_org_id)
    set_operating_mode(pg_conn, project_id, "coaching")
    task_id = seed_task(pg_conn, project_id, "Ship widget", status="in_progress")
    seed_task_update(pg_conn, task_id, "Deployed to production, closing this out.")

    llm = FakeLLMClient([
        tool_call_result([
            ("c1", "suggest_task_update", {
                "task_id": task_id, "field": "status", "new_value": "done",
                "rationale": "Task update says it was deployed and closed out.",
            }),
        ]),
        text_result("Reviewed all tasks."),
    ])
    result = run_task_update_scan(pg_conn, task_update_entitled_org_id, project_id, llm_client=llm)

    assert result["suggested_count"] == 1
    row = pg_conn.execute("SELECT status FROM tasks WHERE id = %s", (task_id,)).fetchone()
    assert row["status"] == "in_progress"
    log_row = pg_conn.execute(
        "SELECT status FROM task_update_log WHERE task_id = %s", (task_id,)
    ).fetchone()
    assert log_row["status"] == "pending"


def test_task_with_no_clear_signal_gets_no_suggestion(pg_conn, task_update_entitled_org_id):
    project_id = _create_project(pg_conn, task_update_entitled_org_id)
    seed_task(pg_conn, project_id, "Some quiet task", status="in_progress")

    llm = FakeLLMClient([text_result("Nothing needs attention this run.")])
    result = run_task_update_scan(pg_conn, task_update_entitled_org_id, project_id, llm_client=llm)

    assert result["applied_count"] == 0
    assert result["suggested_count"] == 0
    count = pg_conn.execute("SELECT count(*) AS n FROM task_update_log").fetchone()["n"]
    assert count == 0


def test_no_native_tasks_short_circuits_without_calling_the_model(pg_conn, task_update_entitled_org_id):
    project_id = _create_project(pg_conn, task_update_entitled_org_id)

    class _RaisingLLM:
        def send(self, **kwargs):
            raise AssertionError("should never be called when there are no native tasks")

    result = run_task_update_scan(pg_conn, task_update_entitled_org_id, project_id, llm_client=_RaisingLLM())

    assert result["applied_count"] == 0
    assert result["suggested_count"] == 0


def test_entitlement_gate_blocks_scan_when_not_granted(pg_conn, org_id):
    project_id = _create_project(pg_conn, org_id)  # no grant_entitlement call

    from pmo_agents.entitlements import EntitlementError

    with pytest.raises(EntitlementError):
        run_task_update_scan(pg_conn, org_id, project_id, llm_client=FakeLLMClient([text_result("x")]))
