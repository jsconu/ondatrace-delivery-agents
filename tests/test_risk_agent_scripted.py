from datetime import date, datetime, timedelta, timezone

import pytest
from psycopg.types.json import Jsonb

from pmo_agents import memory
from pmo_agents.agent_config import set_config
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.operating_mode import COACHING_MODE_GUIDANCE, set_operating_mode
from pmo_agents.risk_agent.agent import run_risk_scan
from pmo_agents.risk_agent.tools import mark_issue_wont_fix, resolve_issue
from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result
from tests.fixtures.risk_fixtures import seed_task_dependency, set_known_risks
from tests.fixtures.status_fixtures import seed_comms, seed_status_report, seed_task, seed_task_update


@pytest.fixture()
def risk_entitled_org_id(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "risk")
    return org_id


def _create_project(conn, org_id, scope_in=None, known_risks=None):
    row = conn.execute(
        "INSERT INTO projects (org_id, project_name, scope_in, known_risks, status) "
        "VALUES (%s, %s, %s, %s, 'finalized') RETURNING id",
        (org_id, "Test Project", Jsonb(scope_in or []), Jsonb(known_risks or [])),
    ).fetchone()
    return str(row["id"])


NO_OP_SCRIPT = [text_result("Reviewed, nothing further to add.")]


def test_overdue_chain_produces_one_issue_with_three_item_evidence(pg_conn, risk_entitled_org_id):
    # dependency_chain is issue-classified (PM-interview-calibrated, 2026-09-01): a task IS
    # already overdue and blocking downstream work -- something that already happened, not a maybe.
    project_id = _create_project(pg_conn, risk_entitled_org_id)
    due = date.today() - timedelta(days=10)
    a = seed_task(pg_conn, project_id, "A", status="in_progress", due_date=due)
    b = seed_task(pg_conn, project_id, "B", status="in_progress", due_date=due)
    c = seed_task(pg_conn, project_id, "C", status="in_progress", due_date=due)
    seed_task_dependency(pg_conn, b, a)
    seed_task_dependency(pg_conn, c, b)

    llm = FakeLLMClient(NO_OP_SCRIPT)
    result = run_risk_scan(pg_conn, risk_entitled_org_id, project_id, llm_client=llm)

    assert result["issue_count"] == 1
    row = pg_conn.execute(
        "SELECT evidence FROM issue_log WHERE project_id = %s AND category = 'dependency'",
        (project_id,),
    ).fetchone()
    assert len(row["evidence"]) == 3


def test_slack_erosion_between_seeded_tasks_creates_risk(pg_conn, risk_entitled_org_id):
    project_id = _create_project(pg_conn, risk_entitled_org_id)
    predecessor_due = date.today() + timedelta(days=10)  # not overdue
    a = seed_task(pg_conn, project_id, "A", status="in_progress", due_date=predecessor_due)
    b = seed_task(pg_conn, project_id, "B", status="not_started", planned_start_date=predecessor_due)
    seed_task_dependency(pg_conn, b, a)

    llm = FakeLLMClient(NO_OP_SCRIPT)
    run_risk_scan(pg_conn, risk_entitled_org_id, project_id, llm_client=llm)

    row = pg_conn.execute(
        "SELECT severity FROM risk_register WHERE project_id = %s AND risk_key = %s",
        (project_id, f"slack_erosion:{a}:{b}"),
    ).fetchone()
    assert row is not None
    assert row["severity"] == "high"  # zero-day buffer


def test_clustered_technical_debt_language_on_done_task_creates_issue(pg_conn, risk_entitled_org_id):
    # technical_debt is issue-classified: a shortcut was ALREADY taken (a specific past event).
    project_id = _create_project(pg_conn, risk_entitled_org_id)
    task_id = seed_task(pg_conn, project_id, "Payment integration", status="done")
    seed_task_update(pg_conn, task_id, "just a temporary fix for now")
    seed_task_update(pg_conn, task_id, "will need to revisit this later")

    llm = FakeLLMClient(NO_OP_SCRIPT)
    run_risk_scan(pg_conn, risk_entitled_org_id, project_id, llm_client=llm)

    row = pg_conn.execute(
        "SELECT * FROM issue_log WHERE project_id = %s AND issue_key = %s",
        (project_id, f"technical_debt:task:{task_id}"),
    ).fetchone()
    assert row is not None


def test_known_risk_similar_to_candidate_suppresses_new_row(pg_conn, risk_entitled_org_id):
    project_id = _create_project(
        pg_conn, risk_entitled_org_id,
        known_risks=[{"text": "Task X has been reopened after being marked done previously",
                       "confidence": "confirmed"}],
    )
    # reopened_count is trigger-derived, not settable at seed time -- exercise it via UPDATE.
    task_id = seed_task(pg_conn, project_id, "Task X")
    pg_conn.execute("UPDATE tasks SET status = 'done' WHERE id = %s", (task_id,))
    pg_conn.execute("UPDATE tasks SET status = 'in_progress' WHERE id = %s", (task_id,))

    llm = FakeLLMClient(NO_OP_SCRIPT)
    result = run_risk_scan(pg_conn, risk_entitled_org_id, project_id, llm_client=llm)

    assert len(result["suppressed_known_risks"]) == 1
    row = pg_conn.execute(
        "SELECT * FROM issue_log WHERE project_id = %s AND issue_key = %s",
        (project_id, f"reopened_work:{task_id}"),
    ).fetchone()
    assert row is None


def test_config_threshold_change_flips_severity(pg_conn, risk_entitled_org_id):
    project_id = _create_project(pg_conn, risk_entitled_org_id)
    due = date.today() - timedelta(days=10)
    a = seed_task(pg_conn, project_id, "A", status="in_progress", due_date=due)
    b = seed_task(pg_conn, project_id, "B", status="in_progress", due_date=due)
    seed_task_dependency(pg_conn, b, a)

    set_config(pg_conn, "risk", "rubric_thresholds", {"dependency_chain_high_days": 100}, org_id=risk_entitled_org_id)
    lenient_llm = FakeLLMClient(NO_OP_SCRIPT)
    run_risk_scan(pg_conn, risk_entitled_org_id, project_id, llm_client=lenient_llm)
    lenient_row = pg_conn.execute(
        "SELECT severity FROM issue_log WHERE project_id = %s AND category = 'dependency'",
        (project_id,),
    ).fetchone()

    set_config(pg_conn, "risk", "rubric_thresholds", {"dependency_chain_high_days": 1}, org_id=risk_entitled_org_id)
    strict_llm = FakeLLMClient(NO_OP_SCRIPT)
    run_risk_scan(pg_conn, risk_entitled_org_id, project_id, llm_client=strict_llm)
    strict_row = pg_conn.execute(
        "SELECT severity FROM issue_log WHERE project_id = %s AND category = 'dependency'",
        (project_id,),
    ).fetchone()

    assert lenient_row["severity"] != strict_row["severity"]


def test_smuggled_severity_field_in_upsert_risk_is_ignored(pg_conn, risk_entitled_org_id):
    project_id = _create_project(pg_conn, risk_entitled_org_id)
    task_id = seed_task(pg_conn, project_id, "Task X")
    pg_conn.execute("UPDATE tasks SET status = 'done' WHERE id = %s", (task_id,))
    pg_conn.execute("UPDATE tasks SET status = 'in_progress' WHERE id = %s", (task_id,))

    risk_key = f"reopened_work:{task_id}"
    llm = FakeLLMClient(
        [
            tool_call_result(
                [("c1", "upsert_risk", {"risk_key": risk_key, "severity": "critical", "suggested_action": "fix it"})]
            ),
            text_result("done"),
        ]
    )
    run_risk_scan(pg_conn, risk_entitled_org_id, project_id, llm_client=llm)

    row = pg_conn.execute(
        "SELECT severity, suggested_action FROM issue_log WHERE project_id = %s AND issue_key = %s",
        (project_id, risk_key),
    ).fetchone()
    assert row["severity"] != "critical"  # the smuggled field never reaches the DB
    assert row["suggested_action"] == "fix it"  # the legitimate field does


def test_double_upsert_risk_call_for_same_key_only_persists_one_row(pg_conn, risk_entitled_org_id):
    project_id = _create_project(pg_conn, risk_entitled_org_id)
    task_id = seed_task(pg_conn, project_id, "Task X")
    pg_conn.execute("UPDATE tasks SET status = 'done' WHERE id = %s", (task_id,))
    pg_conn.execute("UPDATE tasks SET status = 'in_progress' WHERE id = %s", (task_id,))

    risk_key = f"reopened_work:{task_id}"
    llm = FakeLLMClient(
        [
            tool_call_result(
                [
                    ("c1", "upsert_risk", {"risk_key": risk_key, "suggested_action": "first"}),
                    ("c2", "upsert_risk", {"risk_key": risk_key, "suggested_action": "second"}),
                ]
            ),
            text_result("done"),
        ]
    )
    run_risk_scan(pg_conn, risk_entitled_org_id, project_id, llm_client=llm)

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM issue_log WHERE project_id = %s AND issue_key = %s",
        (project_id, risk_key),
    ).fetchone()["n"]
    assert count == 1


def test_run_risk_scan_uses_ownerless_fallback_when_no_status_report_exists(pg_conn, risk_entitled_org_id):
    # ownerless is issue-classified: a task IS already blocked with no owner.
    project_id = _create_project(pg_conn, risk_entitled_org_id)
    old = datetime.now(timezone.utc) - timedelta(days=9)
    task_id = seed_task(pg_conn, project_id, "Unassigned blocked task", status="blocked", created_at=old)
    # no status_reports row seeded -- run_risk_scan must fall into the raw-task-data-only path

    llm = FakeLLMClient(NO_OP_SCRIPT)
    run_risk_scan(pg_conn, risk_entitled_org_id, project_id, llm_client=llm)

    row = pg_conn.execute(
        "SELECT category, evidence FROM issue_log WHERE project_id = %s AND issue_key = %s",
        (project_id, f"ownerless:task:{task_id}"),
    ).fetchone()
    assert row is not None
    assert row["category"] == "resource"
    assert row["evidence"][0]["age_source"] == "updated_at_proxy"


def test_run_risk_scan_ownerless_fallback_upgrades_to_status_backed_row_without_duplicating(pg_conn, risk_entitled_org_id):
    project_id = _create_project(pg_conn, risk_entitled_org_id)
    old = datetime.now(timezone.utc) - timedelta(days=9)
    task_id = seed_task(pg_conn, project_id, "Unassigned blocked task", status="blocked", created_at=old)

    llm1 = FakeLLMClient(NO_OP_SCRIPT)
    run_risk_scan(pg_conn, risk_entitled_org_id, project_id, llm_client=llm1)
    first_row = pg_conn.execute(
        "SELECT id, evidence FROM issue_log WHERE project_id = %s AND issue_key = %s",
        (project_id, f"ownerless:task:{task_id}"),
    ).fetchone()
    assert first_row is not None

    # Now Status Agent output becomes available for this project, with the same task as a blocker.
    seed_status_report(
        pg_conn, project_id, overall_status="at_risk",
        blockers=[{"item_type": "task", "item_id": task_id, "title": "Unassigned blocked task",
                   "owner": None, "age_days": 12}],
    )

    llm2 = FakeLLMClient(NO_OP_SCRIPT)
    run_risk_scan(pg_conn, risk_entitled_org_id, project_id, llm_client=llm2)

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM issue_log WHERE project_id = %s AND issue_key = %s",
        (project_id, f"ownerless:task:{task_id}"),
    ).fetchone()["n"]
    assert count == 1  # same identity, not duplicated

    second_row = pg_conn.execute(
        "SELECT id, evidence FROM issue_log WHERE project_id = %s AND issue_key = %s",
        (project_id, f"ownerless:task:{task_id}"),
    ).fetchone()
    assert second_row["id"] == first_row["id"]  # same row, upgraded in place
    assert second_row["evidence"][0]["age_days"] == 12  # now the Status-backed shape, not the fallback's


def test_fallback_upsert_runs_when_model_never_calls_upsert_risk(pg_conn, risk_entitled_org_id):
    project_id = _create_project(pg_conn, risk_entitled_org_id)
    task_id = seed_task(pg_conn, project_id, "Task X")
    pg_conn.execute("UPDATE tasks SET status = 'done' WHERE id = %s", (task_id,))
    pg_conn.execute("UPDATE tasks SET status = 'in_progress' WHERE id = %s", (task_id,))

    llm = FakeLLMClient(NO_OP_SCRIPT)
    result = run_risk_scan(pg_conn, risk_entitled_org_id, project_id, llm_client=llm)

    assert result["issue_count"] == 1
    row = pg_conn.execute(
        "SELECT * FROM issue_log WHERE project_id = %s AND issue_key = %s",
        (project_id, f"reopened_work:{task_id}"),
    ).fetchone()
    assert row is not None


def test_single_scan_routes_risk_and_issue_candidates_to_separate_tables(pg_conn, risk_entitled_org_id):
    project_id = _create_project(pg_conn, risk_entitled_org_id)
    # A risk candidate (slack_erosion): eroding but not yet overdue.
    predecessor_due = date.today() + timedelta(days=10)
    a = seed_task(pg_conn, project_id, "A", status="in_progress", due_date=predecessor_due)
    b = seed_task(pg_conn, project_id, "B", status="not_started", planned_start_date=predecessor_due)
    seed_task_dependency(pg_conn, b, a)
    # An issue candidate (dependency_chain): already overdue.
    due = date.today() - timedelta(days=10)
    c = seed_task(pg_conn, project_id, "C", status="in_progress", due_date=due)
    d = seed_task(pg_conn, project_id, "D", status="in_progress", due_date=due)
    seed_task_dependency(pg_conn, d, c)

    llm = FakeLLMClient(NO_OP_SCRIPT)
    result = run_risk_scan(pg_conn, risk_entitled_org_id, project_id, llm_client=llm)

    assert result["risk_count"] == 1
    assert result["issue_count"] == 1
    risk_count = pg_conn.execute(
        "SELECT count(*) AS n FROM risk_register WHERE project_id = %s", (project_id,)
    ).fetchone()["n"]
    issue_count = pg_conn.execute(
        "SELECT count(*) AS n FROM issue_log WHERE project_id = %s", (project_id,)
    ).fetchone()["n"]
    assert risk_count == 1
    assert issue_count == 1


def test_close_stale_issues_resolves_without_touching_wont_fix_rows(pg_conn, risk_entitled_org_id):
    project_id = _create_project(pg_conn, risk_entitled_org_id)
    old = datetime.now(timezone.utc) - timedelta(days=9)
    still_blocked = seed_task(pg_conn, project_id, "Still blocked", status="blocked", created_at=old)
    will_unblock = seed_task(pg_conn, project_id, "Will unblock", status="blocked", created_at=old)

    llm1 = FakeLLMClient(NO_OP_SCRIPT)
    run_risk_scan(pg_conn, risk_entitled_org_id, project_id, llm_client=llm1)

    # Manually mark the "will unblock" issue won't-fix, then actually unblock the task so its
    # detector stops firing -- close_stale_issues must never flip a wont_fix row back to resolved.
    wont_fix_row = pg_conn.execute(
        "SELECT id FROM issue_log WHERE project_id = %s AND issue_key = %s",
        (project_id, f"ownerless:task:{will_unblock}"),
    ).fetchone()
    mark_issue_wont_fix(pg_conn, project_id, str(wont_fix_row["id"]), "Jane Doe")
    pg_conn.execute("UPDATE tasks SET owner = 'Bob' WHERE id = %s", (will_unblock,))

    llm2 = FakeLLMClient(NO_OP_SCRIPT)
    run_risk_scan(pg_conn, risk_entitled_org_id, project_id, llm_client=llm2)

    still_blocked_row = pg_conn.execute(
        "SELECT status FROM issue_log WHERE project_id = %s AND issue_key = %s",
        (project_id, f"ownerless:task:{still_blocked}"),
    ).fetchone()
    assert still_blocked_row["status"] == "open"

    wont_fix_after = pg_conn.execute(
        "SELECT status FROM issue_log WHERE id = %s", (wont_fix_row["id"],)
    ).fetchone()
    assert wont_fix_after["status"] == "wont_fix"  # never silently overwritten


def test_resolved_issue_flips_back_to_open_on_redetection(pg_conn, risk_entitled_org_id):
    project_id = _create_project(pg_conn, risk_entitled_org_id)
    old = datetime.now(timezone.utc) - timedelta(days=9)
    task_id = seed_task(pg_conn, project_id, "Unassigned blocked task", status="blocked", created_at=old)

    llm1 = FakeLLMClient(NO_OP_SCRIPT)
    run_risk_scan(pg_conn, risk_entitled_org_id, project_id, llm_client=llm1)
    row = pg_conn.execute(
        "SELECT id FROM issue_log WHERE project_id = %s AND issue_key = %s",
        (project_id, f"ownerless:task:{task_id}"),
    ).fetchone()
    resolve_issue(pg_conn, project_id, str(row["id"]), "Jane Doe", "Assigned an owner manually.")

    resolved_row = pg_conn.execute("SELECT status FROM issue_log WHERE id = %s", (row["id"],)).fetchone()
    assert resolved_row["status"] == "resolved"

    # The condition recurs (still blocked, still no owner) -- next scan flips it back to open,
    # same row, no new instance -- "once closed, closed... shows up again on its own next
    # detection pass, nothing more elaborate" (PM-interview-calibrated, 2026-09-01).
    llm2 = FakeLLMClient(NO_OP_SCRIPT)
    run_risk_scan(pg_conn, risk_entitled_org_id, project_id, llm_client=llm2)
    reopened_row = pg_conn.execute(
        "SELECT id, status, resolved_by FROM issue_log WHERE project_id = %s AND issue_key = %s",
        (project_id, f"ownerless:task:{task_id}"),
    ).fetchone()
    assert reopened_row["id"] == row["id"]
    assert reopened_row["status"] == "open"
    assert reopened_row["resolved_by"] == "Jane Doe"  # historical trace survives the reopen


def test_coaching_mode_project_gets_guidance_in_system_prompt(pg_conn, risk_entitled_org_id):
    project_id = _create_project(pg_conn, risk_entitled_org_id)
    set_operating_mode(pg_conn, project_id, "coaching")

    llm = FakeLLMClient(NO_OP_SCRIPT)
    run_risk_scan(pg_conn, risk_entitled_org_id, project_id, llm_client=llm)

    assert COACHING_MODE_GUIDANCE in llm.system_log[0]


def test_autonomous_mode_project_has_no_coaching_guidance(pg_conn, risk_entitled_org_id):
    project_id = _create_project(pg_conn, risk_entitled_org_id)  # default operating_mode

    llm = FakeLLMClient(NO_OP_SCRIPT)
    run_risk_scan(pg_conn, risk_entitled_org_id, project_id, llm_client=llm)

    assert COACHING_MODE_GUIDANCE not in llm.system_log[0]


def test_approved_lessons_matching_the_project_reach_the_prompt_and_unapproved_ones_do_not(
    pg_conn, risk_entitled_org_id,
):
    project_id = _create_project(pg_conn, risk_entitled_org_id, scope_in=["Vendor data migration"])
    memory.remember(
        pg_conn, risk_entitled_org_id, kind="lesson", content="Vendor migrations slip at UAT.", source="manual",
    )
    memory.remember(
        pg_conn, risk_entitled_org_id, kind="lesson", content="Vendor contracts take six weeks.",
        source="retrospective",  # still proposed -- must not reach the model
    )
    memory.remember(
        pg_conn, risk_entitled_org_id, kind="lesson", content="Executives want one-page summaries.", source="manual",
    )

    llm = FakeLLMClient(NO_OP_SCRIPT)
    run_risk_scan(pg_conn, risk_entitled_org_id, project_id, llm_client=llm)

    initial_message = llm.sent_messages_log[0][0]["content"]
    assert "Vendor migrations slip at UAT." in initial_message
    assert "Vendor contracts take six weeks." not in initial_message
    assert "Executives want one-page summaries." not in initial_message  # nothing in common with this project
