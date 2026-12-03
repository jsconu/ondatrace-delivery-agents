from datetime import date, datetime, timedelta, timezone

import pytest
from psycopg.types.json import Jsonb

from pmo_agents.agent_config import set_config
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.operating_mode import COACHING_MODE_GUIDANCE, set_operating_mode
from pmo_agents.status_agent.agent import run_status_check
from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result
from tests.fixtures.status_fixtures import (
    seed_milestone,
    seed_status_report,
    seed_task,
    seed_task_update,
)


@pytest.fixture()
def status_entitled_org_id(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "status")
    return org_id


def _create_project(conn, org_id):
    row = conn.execute(
        "INSERT INTO projects (org_id, project_name, objectives, status) "
        "VALUES (%s, %s, %s, 'finalized') RETURNING id",
        (org_id, "Test Project", Jsonb([])),
    ).fetchone()
    return str(row["id"])


SAVE_ONLY_SCRIPT = [
    tool_call_result([("c1", "save_status_report", {"narrative_summary": "Test narrative."})]),
    text_result("Done."),
]


def test_overdue_milestone_classifies_off_track_with_citation(pg_conn, status_entitled_org_id):
    project_id = _create_project(pg_conn, status_entitled_org_id)
    seed_milestone(pg_conn, project_id, "Launch", target_date=date(2020, 1, 1))
    seed_task(pg_conn, project_id, "Some task")

    llm = FakeLLMClient(SAVE_ONLY_SCRIPT)
    result = run_status_check(pg_conn, status_entitled_org_id, project_id, llm_client=llm)

    assert result["overall_status"] == "off_track"
    assert any("Launch" in c for c in result["status_citations"])

    row = pg_conn.execute(
        "SELECT overall_status, status_citations FROM status_reports WHERE project_id = %s",
        (project_id,),
    ).fetchone()
    assert row["overall_status"] == "off_track"


def test_budget_overrun_classifies_off_track_end_to_end(pg_conn, status_entitled_org_id):
    from pmo_agents.budget.tools import create_expense_entry, set_budget_amount

    project_id = _create_project(pg_conn, status_entitled_org_id)
    seed_task(pg_conn, project_id, "Some task", created_at=datetime.now(timezone.utc))
    set_budget_amount(pg_conn, project_id, 1000)
    create_expense_entry(pg_conn, project_id, "Overrun expense", 2000, date(2026, 1, 5))

    llm = FakeLLMClient(SAVE_ONLY_SCRIPT)
    result = run_status_check(pg_conn, status_entitled_org_id, project_id, llm_client=llm)

    assert result["overall_status"] == "off_track"
    assert any("Budget burn rate" in c for c in result["status_citations"])


def test_no_budget_amount_set_skips_budget_check_end_to_end(pg_conn, status_entitled_org_id):
    project_id = _create_project(pg_conn, status_entitled_org_id)
    seed_task(pg_conn, project_id, "Some task", created_at=datetime.now(timezone.utc))
    # No budget_amount, no expenses -- the check must be skipped entirely, never guessed.

    llm = FakeLLMClient(SAVE_ONLY_SCRIPT)
    result = run_status_check(pg_conn, status_entitled_org_id, project_id, llm_client=llm)

    assert result["overall_status"] == "on_track"
    assert not any("Budget" in c for c in result["status_citations"])


def test_metric_off_target_classifies_at_risk_end_to_end(pg_conn, status_entitled_org_id):
    from pmo_agents.metrics.tools import create_metric_definition, create_metric_value

    project_id = _create_project(pg_conn, status_entitled_org_id)
    seed_task(pg_conn, project_id, "Some task", created_at=datetime.now(timezone.utc))
    metric_id = create_metric_definition(
        pg_conn, project_id, "Sprint velocity", target_value=40, direction="higher_is_better",
    )
    create_metric_value(pg_conn, metric_id, 25, date(2026, 1, 5))

    llm = FakeLLMClient(SAVE_ONLY_SCRIPT)
    result = run_status_check(pg_conn, status_entitled_org_id, project_id, llm_client=llm)

    assert result["overall_status"] == "at_risk"
    assert any("Sprint velocity" in c for c in result["status_citations"])


def test_metric_with_no_target_never_affects_classification(pg_conn, status_entitled_org_id):
    from pmo_agents.metrics.tools import create_metric_definition, create_metric_value

    project_id = _create_project(pg_conn, status_entitled_org_id)
    seed_task(pg_conn, project_id, "Some task", created_at=datetime.now(timezone.utc))
    metric_id = create_metric_definition(pg_conn, project_id, "Just tracking this")  # no target/direction
    create_metric_value(pg_conn, metric_id, 1000, date(2026, 1, 5))  # wildly "off" but no target set

    llm = FakeLLMClient(SAVE_ONLY_SCRIPT)
    result = run_status_check(pg_conn, status_entitled_org_id, project_id, llm_client=llm)

    assert result["overall_status"] == "on_track"
    assert not any("Metric" in c for c in result["status_citations"])


def test_sparse_data_gives_insufficient_data_not_on_track(pg_conn, status_entitled_org_id):
    project_id = _create_project(pg_conn, status_entitled_org_id)
    # a task with activity long ago, well outside the recency window
    seed_task(
        pg_conn, project_id, "Old task",
        created_at=datetime(2020, 1, 1),
    )

    llm = FakeLLMClient(SAVE_ONLY_SCRIPT)
    result = run_status_check(pg_conn, status_entitled_org_id, project_id, llm_client=llm)

    assert result["overall_status"] == "insufficient_data"
    assert result["confidence"] == "low"


def test_two_consecutive_runs_reflect_delta_not_repetition(pg_conn, status_entitled_org_id):
    project_id = _create_project(pg_conn, status_entitled_org_id)
    # Controlled via explicit INSERT-time timestamps rather than a later UPDATE: `tasks` has a
    # BEFORE UPDATE trigger that unconditionally overwrites updated_at with now(), and now() is
    # frozen for this whole test's transaction anyway (pg_conn's isolation fixture never commits)
    # -- an UPDATE could never produce a genuinely later updated_at here. Instead: seed the task
    # already done at a fixed past timestamp, then control whether that timestamp falls before or
    # after the "prior report" boundary by choosing what we seed as the prior report.
    task_done_at = datetime.now(timezone.utc) - timedelta(days=1)
    seed_task(pg_conn, project_id, "Completed task", status="done", created_at=task_done_at)

    # Run 1: no prior report yet -> first-run bootstrap window includes yesterday's completion.
    llm1 = FakeLLMClient(SAVE_ONLY_SCRIPT)
    result1 = run_status_check(pg_conn, status_entitled_org_id, project_id, llm_client=llm1)
    row1 = pg_conn.execute(
        "SELECT accomplishments FROM status_reports WHERE id = %s", (result1["status_report_id"],)
    ).fetchone()
    assert len(row1["accomplishments"]) == 1

    # Seed a "prior report" dated AFTER the task's completion -- as if a report already covered
    # it -- then run again: the same completed task must NOT be re-reported as an accomplishment.
    seed_status_report(
        pg_conn, project_id, overall_status="on_track", created_at=datetime.now(timezone.utc),
    )
    llm2 = FakeLLMClient(SAVE_ONLY_SCRIPT)
    result2 = run_status_check(pg_conn, status_entitled_org_id, project_id, llm_client=llm2)
    row2 = pg_conn.execute(
        "SELECT accomplishments FROM status_reports WHERE id = %s", (result2["status_report_id"],)
    ).fetchone()
    assert row2["accomplishments"] == []  # already covered by the seeded prior report


def test_rubric_threshold_change_flips_classification_between_runs(pg_conn, status_entitled_org_id):
    project_id = _create_project(pg_conn, status_entitled_org_id)
    now = datetime.now()
    due_date = (now - timedelta(days=5)).date()
    task_ids = [
        seed_task(
            pg_conn, project_id, f"Task {i}", status="in_progress", due_date=due_date,
            created_at=now - timedelta(days=30),
        )
        for i in range(3)
    ]
    # only 1 of 3 has an update since due (recent, after due_date) -- the other 2/3 = 67% are stale
    seed_task_update(pg_conn, task_ids[0], "Made progress", created_at=now - timedelta(days=1))

    set_config(pg_conn, "status", "rubric_thresholds", {"at_risk_stale_pct": 0.9}, org_id=status_entitled_org_id)
    lenient_llm = FakeLLMClient(SAVE_ONLY_SCRIPT)
    lenient_result = run_status_check(pg_conn, status_entitled_org_id, project_id, llm_client=lenient_llm)

    set_config(pg_conn, "status", "rubric_thresholds", {"at_risk_stale_pct": 0.1}, org_id=status_entitled_org_id)
    strict_llm = FakeLLMClient(SAVE_ONLY_SCRIPT)
    strict_result = run_status_check(pg_conn, status_entitled_org_id, project_id, llm_client=strict_llm)

    assert lenient_result["overall_status"] != strict_result["overall_status"]


def test_off_track_with_no_prior_warning_creates_exactly_one_escalation(pg_conn, status_entitled_org_id):
    project_id = _create_project(pg_conn, status_entitled_org_id)
    seed_milestone(pg_conn, project_id, "Launch", target_date=date(2020, 1, 1))
    seed_task(pg_conn, project_id, "Some task")

    llm1 = FakeLLMClient(SAVE_ONLY_SCRIPT)
    run_status_check(pg_conn, status_entitled_org_id, project_id, llm_client=llm1)

    llm2 = FakeLLMClient(SAVE_ONLY_SCRIPT)
    run_status_check(pg_conn, status_entitled_org_id, project_id, llm_client=llm2)

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM orchestration_log WHERE event_type = 'status_escalation'"
    ).fetchone()["n"]
    assert count == 1  # not duplicated on the second consecutive off_track run


def test_fallback_save_when_model_never_calls_save_status_report(pg_conn, status_entitled_org_id):
    project_id = _create_project(pg_conn, status_entitled_org_id)
    seed_task(pg_conn, project_id, "Some task")

    llm = FakeLLMClient([text_result("I looked at everything, all good!")])
    result = run_status_check(pg_conn, status_entitled_org_id, project_id, llm_client=llm)

    assert result["iteration_limit_reached"] is False
    row = pg_conn.execute(
        "SELECT narrative_summary FROM status_reports WHERE project_id = %s", (project_id,)
    ).fetchone()
    assert row is not None
    assert "wasn't available" in row["narrative_summary"]


def test_double_save_status_report_call_only_persists_one_row(pg_conn, status_entitled_org_id):
    project_id = _create_project(pg_conn, status_entitled_org_id)
    seed_task(pg_conn, project_id, "Some task")

    llm = FakeLLMClient(
        [
            tool_call_result(
                [
                    ("c1", "save_status_report", {"narrative_summary": "First."}),
                    ("c2", "save_status_report", {"narrative_summary": "Second."}),
                ]
            ),
            text_result("Done."),
        ]
    )
    run_status_check(pg_conn, status_entitled_org_id, project_id, llm_client=llm)

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM status_reports WHERE project_id = %s", (project_id,)
    ).fetchone()["n"]
    assert count == 1


def test_coaching_mode_project_gets_guidance_in_system_prompt(pg_conn, status_entitled_org_id):
    project_id = _create_project(pg_conn, status_entitled_org_id)
    seed_task(pg_conn, project_id, "Some task")
    set_operating_mode(pg_conn, project_id, "coaching")

    llm = FakeLLMClient(SAVE_ONLY_SCRIPT)
    run_status_check(pg_conn, status_entitled_org_id, project_id, llm_client=llm)

    assert COACHING_MODE_GUIDANCE in llm.system_log[0]


def test_autonomous_mode_project_has_no_coaching_guidance(pg_conn, status_entitled_org_id):
    project_id = _create_project(pg_conn, status_entitled_org_id)  # default operating_mode
    seed_task(pg_conn, project_id, "Some task")

    llm = FakeLLMClient(SAVE_ONLY_SCRIPT)
    run_status_check(pg_conn, status_entitled_org_id, project_id, llm_client=llm)

    assert COACHING_MODE_GUIDANCE not in llm.system_log[0]
