import pytest

from pmo_agents.agent_config import set_config
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.operating_mode import set_operating_mode
from pmo_agents.portfolio_agent.agent import run_portfolio_rollup
from pmo_agents.risk_agent.tools import upsert_issue_from_candidate, upsert_risk_from_candidate
from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result
from tests.fixtures.portfolio_fixtures import seed_project
from tests.fixtures.status_fixtures import seed_status_report, seed_task

NO_OP_SCRIPT = [text_result("Reviewed, nothing further to add.")]


@pytest.fixture()
def portfolio_entitled_org_id(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "portfolio")
    return org_id


def test_shared_resource_conflict_produces_one_synthetic_top_risk_entry(pg_conn, portfolio_entitled_org_id):
    org_id = portfolio_entitled_org_id
    projects = [seed_project(pg_conn, org_id, f"Project {i}") for i in range(3)]
    for i, project_id in enumerate(projects):
        seed_status_report(pg_conn, project_id, overall_status="on_track")
        seed_task(pg_conn, project_id, f"Task {i}", owner="Jane", status="blocked")

    llm = FakeLLMClient(list(NO_OP_SCRIPT))
    result = run_portfolio_rollup(pg_conn, org_id, llm_client=llm)

    row = pg_conn.execute(
        "SELECT top_risks FROM portfolio_reports WHERE id = %s", (result["portfolio_report_id"],)
    ).fetchone()
    resource_entries = [r for r in row["top_risks"] if r["source"] == "resource_conflict"]
    assert len(resource_entries) == 1
    assert resource_entries[0]["project_count"] == 3


def test_project_with_no_status_report_flagged_stale_not_on_track(pg_conn, portfolio_entitled_org_id):
    org_id = portfolio_entitled_org_id
    project_id = seed_project(pg_conn, org_id, "No Status Project")
    # deliberately no status_reports row seeded

    llm = FakeLLMClient(list(NO_OP_SCRIPT))
    result = run_portfolio_rollup(pg_conn, org_id, llm_client=llm)

    assert result["portfolio_health"]["stale_no_recent_data"]["count"] == 1

    row = pg_conn.execute(
        "SELECT attention_needed FROM portfolio_reports WHERE id = %s", (result["portfolio_report_id"],)
    ).fetchone()
    matching = [a for a in row["attention_needed"] if a["project_id"] == project_id]
    assert len(matching) == 1
    assert any("no status report" in r for r in matching[0]["reasons"])


def test_config_threshold_change_reorders_attention_needed(pg_conn, portfolio_entitled_org_id):
    org_id = portfolio_entitled_org_id
    p_off_track = seed_project(pg_conn, org_id, "Off Track Project")
    p_risky = seed_project(pg_conn, org_id, "Risky Project")
    seed_status_report(pg_conn, p_off_track, overall_status="off_track")
    seed_status_report(pg_conn, p_risky, overall_status="on_track")
    for i in range(3):
        upsert_risk_from_candidate(
            pg_conn, p_risky, f"risk{i}",
            {"risk_description": f"Risk {i}", "category": "schedule", "severity": "high", "evidence": []},
            None,
        )

    set_config(pg_conn, "portfolio", "rubric_thresholds", {"high_severity_risk_weight": 1}, org_id=org_id)
    llm1 = FakeLLMClient(list(NO_OP_SCRIPT))
    result1 = run_portfolio_rollup(pg_conn, org_id, llm_client=llm1)
    row1 = pg_conn.execute(
        "SELECT attention_needed FROM portfolio_reports WHERE id = %s", (result1["portfolio_report_id"],)
    ).fetchone()
    order1 = [a["project_id"] for a in row1["attention_needed"]]

    set_config(pg_conn, "portfolio", "rubric_thresholds", {"high_severity_risk_weight": 50}, org_id=org_id)
    llm2 = FakeLLMClient(list(NO_OP_SCRIPT))
    result2 = run_portfolio_rollup(pg_conn, org_id, llm_client=llm2)
    row2 = pg_conn.execute(
        "SELECT attention_needed FROM portfolio_reports WHERE id = %s", (result2["portfolio_report_id"],)
    ).fetchone()
    order2 = [a["project_id"] for a in row2["attention_needed"]]

    assert order1[0] == p_off_track  # low risk weight -> off_track (weight 30) still wins
    assert order2[0] == p_risky  # high risk weight -> 3*50=150 beats off_track's 30
    assert order1 != order2


def test_config_threshold_change_reorders_attention_needed_via_issues(pg_conn, portfolio_entitled_org_id):
    org_id = portfolio_entitled_org_id
    p_off_track = seed_project(pg_conn, org_id, "Off Track Project")
    p_issue_heavy = seed_project(pg_conn, org_id, "Issue Heavy Project")
    seed_status_report(pg_conn, p_off_track, overall_status="off_track")
    seed_status_report(pg_conn, p_issue_heavy, overall_status="on_track")
    for i in range(3):
        upsert_issue_from_candidate(
            pg_conn, p_issue_heavy, f"issue{i}",
            {"risk_description": f"Issue {i}", "category": "schedule", "severity": "high", "evidence": []},
            None,
        )

    set_config(pg_conn, "portfolio", "rubric_thresholds", {"high_severity_issue_weight": 1}, org_id=org_id)
    llm1 = FakeLLMClient(list(NO_OP_SCRIPT))
    result1 = run_portfolio_rollup(pg_conn, org_id, llm_client=llm1)
    row1 = pg_conn.execute(
        "SELECT attention_needed FROM portfolio_reports WHERE id = %s", (result1["portfolio_report_id"],)
    ).fetchone()
    order1 = [a["project_id"] for a in row1["attention_needed"]]

    set_config(pg_conn, "portfolio", "rubric_thresholds", {"high_severity_issue_weight": 50}, org_id=org_id)
    llm2 = FakeLLMClient(list(NO_OP_SCRIPT))
    result2 = run_portfolio_rollup(pg_conn, org_id, llm_client=llm2)
    row2 = pg_conn.execute(
        "SELECT attention_needed FROM portfolio_reports WHERE id = %s", (result2["portfolio_report_id"],)
    ).fetchone()
    order2 = [a["project_id"] for a in row2["attention_needed"]]

    assert order1[0] == p_off_track
    assert order2[0] == p_issue_heavy
    assert order1 != order2


def test_portfolio_health_reproducible_across_full_stack(pg_conn, portfolio_entitled_org_id):
    org_id = portfolio_entitled_org_id
    p1 = seed_project(pg_conn, org_id, "P1")
    seed_status_report(pg_conn, p1, overall_status="on_track")
    p2 = seed_project(pg_conn, org_id, "P2")
    seed_status_report(pg_conn, p2, overall_status="on_track")
    p3 = seed_project(pg_conn, org_id, "P3")
    seed_status_report(pg_conn, p3, overall_status="at_risk")
    seed_project(pg_conn, org_id, "P4")  # no status -> stale_no_recent_data

    llm = FakeLLMClient(list(NO_OP_SCRIPT))
    result = run_portfolio_rollup(pg_conn, org_id, llm_client=llm)

    health = result["portfolio_health"]
    assert health["on_track"]["count"] == 2
    assert health["at_risk"]["count"] == 1
    assert health["stale_no_recent_data"]["count"] == 1
    assert health["total_projects"] == 4
    manual_sum = sum(
        health[b]["count"]
        for b in ("on_track", "at_risk", "off_track", "insufficient_data", "stale_no_recent_data")
    )
    assert manual_sum == health["total_projects"]


def test_unknown_group_key_in_save_call_does_not_block_the_run(pg_conn, portfolio_entitled_org_id):
    org_id = portfolio_entitled_org_id
    p1 = seed_project(pg_conn, org_id, "P1")
    seed_status_report(pg_conn, p1, overall_status="on_track")

    llm = FakeLLMClient(
        [
            tool_call_result(
                [("c1", "save_portfolio_report", {"risk_group_themes": [{"group_key": "bogus:key", "theme": "x"}]})]
            ),
            text_result("done"),
        ]
    )
    result = run_portfolio_rollup(pg_conn, org_id, llm_client=llm)
    assert result["portfolio_report_id"] is not None

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM portfolio_reports WHERE org_id = %s", (org_id,)
    ).fetchone()["n"]
    assert count == 1


def test_fallback_save_when_model_never_calls_save_portfolio_report(pg_conn, portfolio_entitled_org_id):
    org_id = portfolio_entitled_org_id
    p1 = seed_project(pg_conn, org_id, "P1")
    seed_status_report(pg_conn, p1, overall_status="on_track")

    llm = FakeLLMClient([text_result("Looked at it, nothing to add.")])
    result = run_portfolio_rollup(pg_conn, org_id, llm_client=llm)

    assert result["iteration_limit_reached"] is False
    count = pg_conn.execute(
        "SELECT count(*) AS n FROM portfolio_reports WHERE org_id = %s", (org_id,)
    ).fetchone()["n"]
    assert count == 1


def test_first_rollup_is_baseline_second_rollup_is_real_trend(pg_conn, portfolio_entitled_org_id):
    org_id = portfolio_entitled_org_id
    p1 = seed_project(pg_conn, org_id, "P1")
    seed_status_report(pg_conn, p1, overall_status="off_track")

    llm1 = FakeLLMClient(list(NO_OP_SCRIPT))
    result1 = run_portfolio_rollup(pg_conn, org_id, llm_client=llm1)
    assert result1["trend"] == "baseline"

    # Seed a second project that's now on_track, simulating improvement since the last rollup.
    p2 = seed_project(pg_conn, org_id, "P2")
    seed_status_report(pg_conn, p2, overall_status="on_track")
    pg_conn.execute("UPDATE projects SET status = 'draft' WHERE id = %s", (p1,))  # remove the off_track project from scope

    llm2 = FakeLLMClient(list(NO_OP_SCRIPT))
    result2 = run_portfolio_rollup(pg_conn, org_id, llm_client=llm2)
    assert result2["trend"] in ("improving", "flat", "degrading")


def test_initial_message_names_each_projects_own_operating_mode(pg_conn, portfolio_entitled_org_id):
    org_id = portfolio_entitled_org_id
    coaching_project = seed_project(pg_conn, org_id, "Coaching Project")
    autonomous_project = seed_project(pg_conn, org_id, "Autonomous Project")
    set_operating_mode(pg_conn, coaching_project, "coaching")
    seed_status_report(pg_conn, coaching_project, overall_status="on_track")
    seed_status_report(pg_conn, autonomous_project, overall_status="on_track")

    llm = FakeLLMClient(list(NO_OP_SCRIPT))
    run_portfolio_rollup(pg_conn, org_id, llm_client=llm)

    initial_message = llm.sent_messages_log[0][0]["content"]
    assert f"[{coaching_project}] coaching" in initial_message
    assert f"[{autonomous_project}] autonomous" in initial_message


def test_capacity_conflict_produces_one_synthetic_top_risk_entry(pg_conn, portfolio_entitled_org_id):
    from datetime import date

    from pmo_agents.resources.tools import create_allocation

    org_id = portfolio_entitled_org_id
    project_a = seed_project(pg_conn, org_id, "Project A")
    project_b = seed_project(pg_conn, org_id, "Project B")
    seed_status_report(pg_conn, project_a, overall_status="on_track")
    seed_status_report(pg_conn, project_b, overall_status="on_track")
    create_allocation(pg_conn, project_a, "Jane Doe", 25, date(2020, 1, 1))
    create_allocation(pg_conn, project_b, "Jane Doe", 20, date(2020, 1, 1))

    llm = FakeLLMClient(list(NO_OP_SCRIPT))
    result = run_portfolio_rollup(pg_conn, org_id, llm_client=llm)

    row = pg_conn.execute(
        "SELECT top_risks FROM portfolio_reports WHERE id = %s", (result["portfolio_report_id"],)
    ).fetchone()
    capacity_entries = [r for r in row["top_risks"] if r["source"] == "capacity_conflict"]
    assert len(capacity_entries) == 1
    assert capacity_entries[0]["project_count"] == 2


def test_cross_project_dependency_produces_one_synthetic_top_risk_entry(pg_conn, portfolio_entitled_org_id):
    from datetime import date, timedelta

    from pmo_agents.schedule.tools import create_dependency, create_task

    org_id = portfolio_entitled_org_id
    project_a = seed_project(pg_conn, org_id, "Project A")
    project_b = seed_project(pg_conn, org_id, "Project B")
    seed_status_report(pg_conn, project_a, overall_status="on_track")
    seed_status_report(pg_conn, project_b, overall_status="on_track")
    root_task = create_task(pg_conn, project_a, "Root task", due_date=date.today() - timedelta(days=20))
    downstream_task = create_task(pg_conn, project_b, "Downstream task")
    create_dependency(pg_conn, org_id, downstream_task, root_task)

    llm = FakeLLMClient(list(NO_OP_SCRIPT))
    result = run_portfolio_rollup(pg_conn, org_id, llm_client=llm)

    row = pg_conn.execute(
        "SELECT top_risks FROM portfolio_reports WHERE id = %s", (result["portfolio_report_id"],)
    ).fetchone()
    cross_project_entries = [r for r in row["top_risks"] if r["source"] == "cross_project_dependency"]
    assert len(cross_project_entries) == 1
    assert cross_project_entries[0]["project_count"] == 2


def test_budget_rollup_flows_through_real_pipeline(pg_conn, portfolio_entitled_org_id):
    from datetime import date

    from pmo_agents.budget.tools import create_expense_entry, set_budget_amount
    from pmo_agents.resources.tools import create_time_entry

    org_id = portfolio_entitled_org_id
    project_id = seed_project(pg_conn, org_id, "Budgeted Project")
    seed_status_report(pg_conn, project_id, overall_status="on_track")
    set_budget_amount(pg_conn, project_id, 5000)
    create_time_entry(pg_conn, project_id, "Jane Doe", 10, date(2026, 1, 5))  # 10 * 100 default rate = 1000
    create_expense_entry(pg_conn, project_id, "Vendor invoice", 500, date(2026, 1, 5))

    llm = FakeLLMClient(list(NO_OP_SCRIPT))
    result = run_portfolio_rollup(pg_conn, org_id, llm_client=llm)

    row = pg_conn.execute(
        "SELECT budget_rollup FROM portfolio_reports WHERE id = %s", (result["portfolio_report_id"],)
    ).fetchone()
    rollup = row["budget_rollup"]
    assert rollup["available"] is True
    project_row = next(p for p in rollup["projects"] if p["project_id"] == project_id)
    assert project_row["budget_amount"] == 5000
    assert project_row["total_spend"] == 1500
    assert project_row["status"] == "under_budget"



def test_shared_portfolio_rollup_excludes_private_source_risks(
    pg_conn, portfolio_entitled_org_id,
):
    org_id = portfolio_entitled_org_id
    project_id = seed_project(pg_conn, org_id, "Customer Launch")
    seed_status_report(pg_conn, project_id, overall_status="on_track")

    private_owner = str(pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('portfolio-private-owner@example.com', 'x') RETURNING id"
    ).fetchone()["id"])
    pg_conn.execute(
        "INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)",
        (private_owner, org_id),
    )
    private_message = str(pg_conn.execute(
        """INSERT INTO inbox_messages
           (org_id, source, body, is_personal, owner_user_id)
           VALUES (%s, 'smartsheet_signal', 'Private launch risk evidence.', true, %s)
           RETURNING id""",
        (org_id, private_owner),
    ).fetchone()["id"])

    upsert_risk_from_candidate(
        pg_conn, project_id, "shared-medium",
        {
            "risk_description": "Shared vendor review may slip the launch.",
            "category": "dependency", "severity": "medium", "evidence": [],
        },
        None,
    )
    upsert_risk_from_candidate(
        pg_conn, project_id, "private-high",
        {
            "risk_description": "Private customer escalation from Smartsheet.",
            "category": "customer", "severity": "high",
            "evidence": [{"inbox_message_id": private_message, "source": "smartsheet_signal"}],
        },
        None,
    )

    result = run_portfolio_rollup(
        pg_conn, org_id, llm_client=FakeLLMClient(list(NO_OP_SCRIPT))
    )
    report = pg_conn.execute(
        "SELECT attention_needed, top_risks FROM portfolio_reports WHERE id = %s",
        (result["portfolio_report_id"],),
    ).fetchone()

    item = next(row for row in report["attention_needed"] if row["project_id"] == project_id)
    assert item["score"] == 3
    assert item["reasons"] == ["1 open medium-severity risk(s) (+3)"]

    serialized = str(report["top_risks"])
    assert "Shared vendor review may slip the launch." in serialized
    assert "Private customer escalation from Smartsheet." not in serialized



def test_shared_portfolio_rollup_excludes_private_source_issues(
    pg_conn, portfolio_entitled_org_id,
):
    org_id = portfolio_entitled_org_id
    project_id = seed_project(pg_conn, org_id, "Customer Launch")
    seed_status_report(pg_conn, project_id, overall_status="on_track")

    private_owner = str(pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('portfolio-private-issue-owner@example.com', 'x') RETURNING id"
    ).fetchone()["id"])
    pg_conn.execute(
        "INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)",
        (private_owner, org_id),
    )
    private_message = str(pg_conn.execute(
        """INSERT INTO inbox_messages
           (org_id, source, body, is_personal, owner_user_id)
           VALUES (%s, 'teams_signal', 'Private issue evidence.', true, %s)
           RETURNING id""",
        (org_id, private_owner),
    ).fetchone()["id"])

    upsert_issue_from_candidate(
        pg_conn, project_id, "shared-medium-issue",
        {
            "risk_description": "Shared launch issue remains visible.",
            "category": "delivery", "severity": "medium", "evidence": [],
        },
        None,
    )
    upsert_issue_from_candidate(
        pg_conn, project_id, "private-high-issue",
        {
            "risk_description": "Private Teams issue must not affect the shared rollup.",
            "category": "customer", "severity": "high",
            "evidence": [{"inbox_message_id": private_message, "source": "teams_signal"}],
        },
        None,
    )

    result = run_portfolio_rollup(
        pg_conn, org_id, llm_client=FakeLLMClient(list(NO_OP_SCRIPT))
    )
    report = pg_conn.execute(
        "SELECT attention_needed FROM portfolio_reports WHERE id = %s",
        (result["portfolio_report_id"],),
    ).fetchone()

    item = next(row for row in report["attention_needed"] if row["project_id"] == project_id)
    assert item["score"] == 3
    assert item["reasons"] == ["1 open medium-severity issue(s) (+3)"]
