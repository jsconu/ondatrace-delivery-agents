"""DB-backed tests proving Orchestrator's 4 doc acceptance criteria through real specialist calls
(FakeLLMClient standing in for the real API, no live network calls) -- this project's established
norm of testing through real cross-agent calls rather than mocks.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from pmo_agents.agent_config import set_config
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.orchestrator_agent import agent as orch_agent
from tests.fixtures.comms_fixtures import seed_comms_draft
from tests.fixtures.email_fixtures import FakeEmailSender
from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result
from tests.fixtures.portfolio_fixtures import seed_project
from tests.fixtures.risk_fixtures import seed_task_dependency
from tests.fixtures.status_fixtures import seed_milestone, seed_task, seed_task_update


def _entitle_all(conn, org_id):
    for name in ("status", "risk", "comms", "portfolio", "intake"):
        grant_entitlement(conn, org_id, name)


def _noop_llm(n=1):
    return FakeLLMClient([text_result("noted") for _ in range(n)])


def _seed_org_member(conn, org_id, email="member@example.com"):
    row = conn.execute(
        "INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)
    ).fetchone()
    conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (row["id"], org_id))
    return email


def _fetch_log(conn, org_id, project_id=None):
    rows = conn.execute(
        "SELECT event_type, routing_decision, conflict_detected FROM orchestration_log "
        "WHERE org_id = %s ORDER BY ctid",
        (org_id,),
    ).fetchall()
    rows = [dict(r) for r in rows]
    if project_id is not None:
        rows = [r for r in rows if r["routing_decision"].get("project_id") == project_id]
    return rows


# --- Acceptance criterion 1: dispatch order for every active project ------------------------

def test_scheduled_cycle_dispatches_status_risk_comms_in_order_and_logs(pg_conn, org_id):
    _entitle_all(pg_conn, org_id)
    projects = []
    for name in ("Project A", "Project B"):
        pid = seed_project(pg_conn, org_id, name)
        seed_milestone(pg_conn, pid, "Launch", target_date=date(2020, 1, 1))
        seed_task(pg_conn, pid, "Some task")
        projects.append(pid)

    result = orch_agent.run_scheduled_cycle(pg_conn, org_id, llm_client=_noop_llm(20))

    for pid in projects:
        entry = result["projects"][pid]
        assert entry["status"]["outcome"] == "dispatched"
        assert entry["status"]["data"]["overall_status"] == "off_track"
        assert entry["risk"]["outcome"] == "dispatched"
        assert entry["comms"]["outcome"] == "dispatched"

        # Filtered to Orchestrator's own event types -- Status Agent may also independently log
        # its own "status_escalation" row (unrelated to Orchestrator's dispatch decisions) when a
        # project newly becomes off_track, which legitimately interleaves but isn't part of the
        # dispatch-order claim being tested here.
        orchestrator_event_types = {
            "scheduled_cycle_status", "scheduled_cycle_risk", "conflict_check", "scheduled_cycle_comms",
        }
        event_sequence = [
            r["event_type"] for r in _fetch_log(pg_conn, org_id, project_id=pid)
            if r["event_type"] in orchestrator_event_types
        ]
        assert event_sequence == [
            "scheduled_cycle_status", "scheduled_cycle_risk", "conflict_check", "scheduled_cycle_comms",
        ]


# --- Acceptance criterion 2: partial failure never blocks the rest of the cycle -------------

def test_scheduled_cycle_tolerates_missing_risk_entitlement_for_org(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "status")
    grant_entitlement(pg_conn, org_id, "comms")
    # deliberately no "risk" entitlement granted
    pid = seed_project(pg_conn, org_id, "Project A")
    seed_milestone(pg_conn, pid, "Launch", target_date=date(2020, 1, 1))
    seed_task(pg_conn, pid, "Some task")

    result = orch_agent.run_scheduled_cycle(pg_conn, org_id, llm_client=_noop_llm(10))

    entry = result["projects"][pid]
    assert entry["status"]["outcome"] == "dispatched"
    assert entry["risk"]["outcome"] == "skipped_not_entitled"
    assert entry["comms"]["outcome"] == "dispatched"  # still drafts off status alone


def test_scheduled_cycle_one_project_exception_does_not_block_others(pg_conn, org_id, monkeypatch):
    _entitle_all(pg_conn, org_id)
    p_fail = seed_project(pg_conn, org_id, "Failing Project")
    seed_task(pg_conn, p_fail, "Some task")
    p_ok = seed_project(pg_conn, org_id, "Healthy Project")
    seed_task(pg_conn, p_ok, "Some task")

    real_run_status_check = orch_agent.run_status_check

    def flaky_run_status_check(conn, org_id_, project_id, **kwargs):
        if project_id == p_fail:
            raise RuntimeError("simulated status failure")
        return real_run_status_check(conn, org_id_, project_id, **kwargs)

    monkeypatch.setattr(orch_agent, "run_status_check", flaky_run_status_check)

    result = orch_agent.run_scheduled_cycle(pg_conn, org_id, llm_client=_noop_llm(10))

    assert result["projects"][p_fail]["status"]["outcome"] == "failed"
    # Risk now runs even when Status failed (doc 10's raw-task-data fallback gap, closed) -- it
    # falls into its own fallback path since no status_reports row exists for p_fail, and finds
    # nothing (the seeded task has no blocked/ownerless signal), so Comms has nothing to escalate.
    assert result["projects"][p_fail]["risk"]["outcome"] == "dispatched"
    assert result["projects"][p_fail]["conflict"] is None
    assert result["projects"][p_fail]["comms"]["outcome"] == "not_triggered"

    assert result["projects"][p_ok]["status"]["outcome"] == "dispatched"

    # The failed project never got a status_reports row -- get_portfolio_view must still complete
    # the rollup for the healthy project, with the failed one explicitly flagged stale rather than
    # omitted or silently treated as on_track.
    view = orch_agent.get_portfolio_view(pg_conn, org_id, llm_client=_noop_llm(5))
    assert view["portfolio"]["outcome"] == "dispatched"
    assert view["freshness"][p_fail]["is_fresh"] is False
    assert view["freshness"][p_fail]["bucket"] == "stale_no_recent_data"

    health = view["portfolio"]["data"]["portfolio_health"]
    assert health["stale_no_recent_data"]["count"] >= 1
    assert health["total_projects"] == 2


# --- Acceptance criterion 3: conflict resolution reaches the downstream Comms draft ----------

def test_conflict_resolution_downstream_comms_reflects_resolved_conclusion(pg_conn, org_id):
    _entitle_all(pg_conn, org_id)
    pid = seed_project(pg_conn, org_id, "Project A")
    task_id = seed_task(pg_conn, pid, "Some task", status="in_progress")
    # Force a NEW high-severity ISSUE this cycle via the real reopened-work heuristic (issue-
    # classified, PM-interview-calibrated split, 2026-09-01) -- reopened_count doesn't affect
    # Status Agent's own rubric, so status still classifies on_track. 6 is the current "high"
    # severity floor (raised from 3 per a 2026-09-01 PM-calibration pass -- see
    # risk_agent/rubric.py's detect_reopened_work_risks).
    pg_conn.execute("UPDATE tasks SET reopened_count = 6 WHERE id = %s", (task_id,))

    result = orch_agent.run_scheduled_cycle(pg_conn, org_id, llm_client=_noop_llm(10))

    entry = result["projects"][pid]
    assert entry["status"]["data"]["overall_status"] == "on_track"
    assert entry["conflict"]["conflict_detected"] is True
    assert entry["conflict"]["raw_status"] == "on_track"
    assert entry["conflict"]["resolved_status"] in ("at_risk", "off_track")
    assert entry["conflict"]["based_on"]["status_report_id"] == entry["status"]["data"]["status_report_id"]
    assert len(entry["conflict"]["based_on"]["risk_ids"]) == 1

    # A detected conflict always escalates, regardless of config thresholds.
    assert entry["comms"]["outcome"] == "dispatched"
    draft_id = entry["comms"]["data"]["draft_id"]
    draft = pg_conn.execute(
        "SELECT source_refs, audience FROM comms_drafts WHERE id = %s", (draft_id,)
    ).fetchone()
    assert draft["audience"] == "escalation"
    source_types = {r["source_type"] for r in draft["source_refs"]}
    assert source_types == {"status", "issue"}


# --- PM-interview-calibrated: customer_facing overrides severity in escalation ----------------

def test_customer_facing_low_severity_risk_still_escalates(pg_conn, org_id):
    """A task originating from a customer_facing backlog item (customer_facing flows through the
    real tasks.backlog_item_id join Risk Agent's fetch_tasks now uses) with only ONE reopen --
    "low" severity under Phase 15's retiered thresholds, nowhere near the normal high/critical
    override -- must still conflict/escalate, because customer_facing overrides severity."""
    _entitle_all(pg_conn, org_id)
    pid = seed_project(pg_conn, org_id, "Project A")

    backlog_item_row = pg_conn.execute(
        "INSERT INTO backlog_items (project_id, title, description, type, scope_fit, "
        "scope_fit_reasoning, status, customer_facing) VALUES (%s, %s, %s, 'story', "
        "'confirmed_in_scope', 'from charter', 'backlog', true) RETURNING id",
        (pid, "Customer-visible feature", "A feature customers directly use"),
    ).fetchone()
    backlog_item_id = str(backlog_item_row["id"])

    task_row = pg_conn.execute(
        "INSERT INTO tasks (project_id, backlog_item_id, title, status) "
        "VALUES (%s, %s, %s, 'in_progress') RETURNING id",
        (pid, backlog_item_id, "Some task"),
    ).fetchone()
    task_id = str(task_row["id"])
    # Exactly one reopen -- "low" severity under the current tiering (high >= 6, medium >= 4).
    pg_conn.execute("UPDATE tasks SET status = 'done' WHERE id = %s", (task_id,))
    pg_conn.execute("UPDATE tasks SET status = 'in_progress' WHERE id = %s", (task_id,))

    result = orch_agent.run_scheduled_cycle(pg_conn, org_id, llm_client=_noop_llm(10))

    entry = result["projects"][pid]
    assert entry["status"]["data"]["overall_status"] == "on_track"

    issue_row = pg_conn.execute(
        "SELECT severity, customer_facing FROM issue_log WHERE project_id = %s "
        "AND issue_key = %s", (pid, f"reopened_work:{task_id}"),
    ).fetchone()
    assert issue_row["severity"] == "low"
    assert issue_row["customer_facing"] is True

    assert entry["conflict"]["conflict_detected"] is True
    assert entry["conflict"]["resolved_status"] == "at_risk"
    assert "customer-facing" in entry["conflict"]["resolution_reason"]
    assert entry["comms"]["outcome"] == "dispatched"


# --- PM-interview-calibrated: milestone proximity tightens severity, unlocking 'critical' ----

def test_imminent_milestone_tightens_severity_to_critical_and_floors_status_off_track(pg_conn, org_id):
    """No detector in risk_agent/rubric.py has ever produced "critical" before this feature --
    orchestrator_agent/routing.py's severity_floor already maps it to 'off_track' (unchanged since
    Phase 7), so this proves the whole path end to end with zero changes to routing.py itself."""
    _entitle_all(pg_conn, org_id)
    pid = seed_project(pg_conn, org_id, "Project A")
    task_id = seed_task(pg_conn, pid, "Some task", status="in_progress")
    # 6 reopens is normally "high" (Phase 15/23's calibrated tier), not "critical" -- the imminent
    # milestone is what pushes it one tier further.
    pg_conn.execute("UPDATE tasks SET reopened_count = 6 WHERE id = %s", (task_id,))
    # Owned, so this doesn't separately trip Status Agent's own unassigned_milestones at_risk
    # check -- isolating milestone-proximity-tightening as the only thing under test here.
    seed_milestone(pg_conn, pid, "Launch", target_date=date.today() + timedelta(days=5), owner="Jane Doe")

    result = orch_agent.run_scheduled_cycle(pg_conn, org_id, llm_client=_noop_llm(10))

    entry = result["projects"][pid]
    assert entry["status"]["data"]["overall_status"] == "on_track"

    issue_row = pg_conn.execute(
        "SELECT severity FROM issue_log WHERE project_id = %s AND issue_key = %s",
        (pid, f"reopened_work:{task_id}"),
    ).fetchone()
    assert issue_row["severity"] == "critical"

    assert entry["conflict"]["conflict_detected"] is True
    assert entry["conflict"]["resolved_status"] == "off_track"  # floored past at_risk


def test_no_upcoming_milestone_leaves_severity_untightened(pg_conn, org_id):
    _entitle_all(pg_conn, org_id)
    pid = seed_project(pg_conn, org_id, "Project A")
    task_id = seed_task(pg_conn, pid, "Some task", status="in_progress")
    pg_conn.execute("UPDATE tasks SET reopened_count = 6 WHERE id = %s", (task_id,))
    # no milestone seeded at all

    orch_agent.run_scheduled_cycle(pg_conn, org_id, llm_client=_noop_llm(10))

    issue_row = pg_conn.execute(
        "SELECT severity FROM issue_log WHERE project_id = %s AND issue_key = %s",
        (pid, f"reopened_work:{task_id}"),
    ).fetchone()
    assert issue_row["severity"] == "high"  # untightened, same as the existing calibrated tier


# --- Doc 10 gap: Risk Agent's raw-task-data fallback, reachable via Orchestrator -------------

def test_scheduled_cycle_dispatches_risk_via_fallback_and_escalates_comms_when_status_not_entitled(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "risk")
    grant_entitlement(pg_conn, org_id, "comms")
    # deliberately no "status" entitlement granted
    pid = seed_project(pg_conn, org_id, "Project A")

    due = date.today() - timedelta(days=20)
    a = seed_task(pg_conn, pid, "A", status="in_progress", due_date=due)
    b = seed_task(pg_conn, pid, "B", status="in_progress", due_date=due)
    seed_task_dependency(pg_conn, b, a)

    old = datetime.now(timezone.utc) - timedelta(days=9)
    seed_task(pg_conn, pid, "Unassigned blocked task", status="blocked", created_at=old)

    result = orch_agent.run_scheduled_cycle(pg_conn, org_id, llm_client=_noop_llm(10))

    entry = result["projects"][pid]
    assert entry["status"]["outcome"] == "skipped_not_entitled"
    assert entry["risk"]["outcome"] == "dispatched"
    assert entry["conflict"] is None  # nothing to reconcile against -- no status this cycle

    issue_keys = {
        r["issue_key"] for r in pg_conn.execute(
            "SELECT issue_key FROM issue_log WHERE project_id = %s", (pid,)
        ).fetchall()
    }
    assert any(k.startswith("dependency_chain:") for k in issue_keys)
    assert any(k.startswith("ownerless:task:") for k in issue_keys)  # the new fallback heuristic ran

    project_log = _fetch_log(pg_conn, org_id, project_id=pid)
    assert not any(r["event_type"] == "conflict_check" for r in project_log)  # skipped, not stub-logged

    # The dependency-chain issue (high severity) is what triggers escalation -- the ownerless
    # fallback issue is medium severity, so it alone wouldn't; this proves both ran correctly.
    assert entry["comms"]["outcome"] == "dispatched"
    draft_id = entry["comms"]["data"]["draft_id"]
    draft = pg_conn.execute(
        "SELECT audience, source_refs FROM comms_drafts WHERE id = %s", (draft_id,)
    ).fetchone()
    assert draft["audience"] == "escalation"
    assert all(r["source_type"] == "issue" for r in draft["source_refs"])  # no fabricated status ref


# --- Acceptance criterion 4: config change alone flips routing behavior ---------------------

def test_config_change_flips_conflict_detection_without_code_change(pg_conn, org_id):
    """Uses two separate, never-before-scanned projects in the same org rather than re-running
    one project twice: a second scan of the SAME project would find its own already-persisted risk
    no longer "new," confounding config as the cause of the flip. Two fresh projects isolate the
    config change as the only variable."""
    _entitle_all(pg_conn, org_id)

    project_default = seed_project(pg_conn, org_id, "Project Default Config")
    task_default = seed_task(pg_conn, project_default, "Some task", status="in_progress")
    # 6 is the current "high" severity floor (raised from 3, see detect_reopened_work_risks).
    pg_conn.execute("UPDATE tasks SET reopened_count = 6 WHERE id = %s", (task_default,))

    result_default = orch_agent.run_scheduled_cycle(pg_conn, org_id, llm_client=_noop_llm(10))
    assert result_default["projects"][project_default]["conflict"]["conflict_detected"] is True

    set_config(pg_conn, "orchestrator", "conflict_resolution", {"override_severities": []}, org_id=org_id)

    project_disabled = seed_project(pg_conn, org_id, "Project Disabled Config")
    task_disabled = seed_task(pg_conn, project_disabled, "Some task", status="in_progress")
    pg_conn.execute("UPDATE tasks SET reopened_count = 6 WHERE id = %s", (task_disabled,))

    result_disabled = orch_agent.run_scheduled_cycle(pg_conn, org_id, llm_client=_noop_llm(20))
    assert result_disabled["projects"][project_disabled]["conflict"]["conflict_detected"] is False


def test_task_updates_dispatches_before_status_and_same_cycle_change_is_reflected(pg_conn, org_id):
    """Proves the Phase 30 ordering claim directly: Status Agent's own deterministic accomplishments
    diff (tasks done since the prior report, or a bootstrap window on a first run) can only include
    this task if Task Update Agent's write happened BEFORE Status Agent ran in this same cycle."""
    _entitle_all(pg_conn, org_id)
    grant_entitlement(pg_conn, org_id, "task_updates")
    project_id = seed_project(pg_conn, org_id, "Project A")
    seed_milestone(pg_conn, project_id, "Launch", target_date=date(2020, 1, 1))
    task_id = seed_task(pg_conn, project_id, "Ship widget", status="in_progress")
    seed_task_update(pg_conn, task_id, "Deployed to production, closing this out.")

    llm = FakeLLMClient(
        [
            tool_call_result([
                ("c1", "suggest_task_update", {
                    "task_id": task_id, "field": "status", "new_value": "done",
                    "rationale": "Deployed per task update.",
                }),
            ]),
            text_result("Reviewed."),
        ]
        + [text_result("noted") for _ in range(10)]
    )

    result = orch_agent.run_scheduled_cycle(pg_conn, org_id, llm_client=llm)

    entry = result["projects"][project_id]
    assert entry["task_updates"]["outcome"] == "dispatched"
    assert entry["task_updates"]["data"]["applied_count"] == 1

    row = pg_conn.execute("SELECT status FROM tasks WHERE id = %s", (task_id,)).fetchone()
    assert row["status"] == "done"

    status_row = pg_conn.execute(
        "SELECT accomplishments FROM status_reports WHERE project_id = %s "
        "ORDER BY created_at DESC LIMIT 1",
        (project_id,),
    ).fetchone()
    accomplishments = status_row["accomplishments"] or []
    assert any(a.get("task_id") == task_id for a in accomplishments)

    log_rows = _fetch_log(pg_conn, org_id, project_id)
    event_types = [r["event_type"] for r in log_rows]
    assert event_types.index("scheduled_cycle_task_updates") < event_types.index("scheduled_cycle_status")


def test_milestone_within_stress_threshold_creates_exactly_one_notification_per_cycle(pg_conn, org_id):
    _entitle_all(pg_conn, org_id)
    pid = seed_project(pg_conn, org_id, "Project A")
    seed_task(pg_conn, pid, "Some task", status="in_progress")
    seed_milestone(pg_conn, pid, "Launch", target_date=date.today() + timedelta(days=5), owner="Jane Doe")

    orch_agent.run_scheduled_cycle(pg_conn, org_id, llm_client=_noop_llm(10))
    orch_agent.run_scheduled_cycle(pg_conn, org_id, llm_client=_noop_llm(10))

    rows = pg_conn.execute(
        "SELECT kind FROM notifications WHERE project_id = %s AND kind = 'milestone_stress'", (pid,)
    ).fetchall()
    assert len(rows) == 1


def test_milestone_stress_notification_emails_org_members_exactly_once(pg_conn, org_id):
    _entitle_all(pg_conn, org_id)
    member_email = _seed_org_member(pg_conn, org_id)
    pid = seed_project(pg_conn, org_id, "Project A")
    seed_task(pg_conn, pid, "Some task", status="in_progress")
    seed_milestone(pg_conn, pid, "Launch", target_date=date.today() + timedelta(days=5), owner="Jane Doe")

    fake_email = FakeEmailSender()
    orch_agent.run_scheduled_cycle(pg_conn, org_id, llm_client=_noop_llm(10), email_sender=fake_email)
    orch_agent.run_scheduled_cycle(pg_conn, org_id, llm_client=_noop_llm(10), email_sender=fake_email)

    assert len(fake_email.sent) == 1
    to_addresses, subject, body = fake_email.sent[0]
    assert to_addresses == [member_email]
    assert "Launch" in subject
    assert "Launch" in body


# --- PM-interview-calibrated: influence-driven comms cadence (Phase 32) --------------------

def _seed_influence(conn, project_id, level="high", name="Alice"):
    conn.execute(
        "INSERT INTO project_stakeholders (project_id, name, role, influence_level) "
        "VALUES (%s, %s, 'VP Sales', %s)",
        (project_id, name, level),
    )


def test_is_comms_cadence_due_pure_function_cases():
    now = datetime(2026, 9, 2, tzinfo=timezone.utc)

    assert orch_agent._is_comms_cadence_due(None, "high", now, {}) is True  # bootstraps immediately

    just_under = now - timedelta(days=2)
    assert orch_agent._is_comms_cadence_due(just_under, "high", now, {}) is False
    at_threshold = now - timedelta(days=3)
    assert orch_agent._is_comms_cadence_due(at_threshold, "high", now, {}) is True
    over_threshold = now - timedelta(days=10)
    assert orch_agent._is_comms_cadence_due(over_threshold, "medium", now, {}) is True
    assert orch_agent._is_comms_cadence_due(now - timedelta(days=5), "medium", now, {}) is False

    assert orch_agent._is_comms_cadence_due(now - timedelta(days=1000), "bogus", now, {}) is False

    # Config override changes the cutoff.
    assert orch_agent._is_comms_cadence_due(
        now - timedelta(days=5), "medium", now, {"comms_cadence_days_by_influence": {"medium": 3}},
    ) is True


def test_cadence_fires_on_first_cycle_with_no_prior_draft(pg_conn, org_id):
    _entitle_all(pg_conn, org_id)
    pid = seed_project(pg_conn, org_id, "Project A")
    seed_task(pg_conn, pid, "Some task", status="in_progress")  # no milestone -> on_track, no comms trigger
    _seed_influence(pg_conn, pid)

    result = orch_agent.run_scheduled_cycle(pg_conn, org_id, llm_client=_noop_llm(10))

    entry = result["projects"][pid]
    assert entry["status"]["data"]["overall_status"] == "on_track"
    assert entry["comms"]["outcome"] == "dispatched"
    draft = pg_conn.execute(
        "SELECT audience FROM comms_drafts WHERE id = %s", (entry["comms"]["data"]["draft_id"],)
    ).fetchone()
    assert draft["audience"] == "internal_team"

    log_rows = _fetch_log(pg_conn, org_id, project_id=pid)
    assert any(r["event_type"] == "scheduled_cycle_comms_cadence" for r in log_rows)


def test_cadence_does_not_refire_with_a_recent_draft(pg_conn, org_id):
    _entitle_all(pg_conn, org_id)
    pid = seed_project(pg_conn, org_id, "Project A")
    seed_task(pg_conn, pid, "Some task", status="in_progress")
    _seed_influence(pg_conn, pid)
    seed_comms_draft(pg_conn, project_id=pid, org_id=org_id)  # created_at defaults to now()

    result = orch_agent.run_scheduled_cycle(pg_conn, org_id, llm_client=_noop_llm(10))

    assert result["projects"][pid]["comms"]["outcome"] == "not_triggered"


def test_cadence_never_fires_with_zero_assessed_stakeholders(pg_conn, org_id):
    _entitle_all(pg_conn, org_id)
    pid = seed_project(pg_conn, org_id, "Project A")
    seed_task(pg_conn, pid, "Some task", status="in_progress")
    # no project_stakeholders rows at all -- no influence signal to drive cadence off of

    result = orch_agent.run_scheduled_cycle(pg_conn, org_id, llm_client=_noop_llm(10))

    assert result["projects"][pid]["comms"]["outcome"] == "not_triggered"


def test_portfolio_cadence_due_with_no_prior_rollup_logs_skip_not_silently(pg_conn, org_id):
    """Bug fix: cadence being due with no portfolio_reports row ever created for this org used to
    fall through with no dispatch AND no orchestration_log entry -- an invisible, never-self-healing
    miss for a fresh org. It must now log a clear, explicit skip and report the same outcome back."""
    _entitle_all(pg_conn, org_id)
    pid = seed_project(pg_conn, org_id, "Project A")
    seed_task(pg_conn, pid, "Some task", status="in_progress")
    set_config(pg_conn, "comms", "portfolio_cadence", {"cadence_days": 7}, org_id=org_id)
    # No portfolio_reports row exists for this org -- fetch_prior_portfolio_report returns None.

    result = orch_agent.run_scheduled_cycle(pg_conn, org_id, llm_client=_noop_llm(10))

    assert result["portfolio_comms"]["outcome"] == "skipped_no_portfolio_report"
    assert result["portfolio_comms"]["data"] is None

    log_rows = _fetch_log(pg_conn, org_id)
    matching = [r for r in log_rows if r["event_type"] == "scheduled_cycle_portfolio_comms_cadence"]
    assert len(matching) == 1
    assert matching[0]["routing_decision"]["outcome"] == "skipped_no_portfolio_report"


def test_event_triggered_dispatch_takes_precedence_over_cadence(pg_conn, org_id):
    """An off_track project with a high-influence stakeholder and no prior draft could in
    principle satisfy both the normal escalation path and cadence -- the if/else structure in
    run_scheduled_cycle guarantees only one draft is ever created per project per cycle."""
    _entitle_all(pg_conn, org_id)
    pid = seed_project(pg_conn, org_id, "Project A")
    seed_milestone(pg_conn, pid, "Launch", target_date=date(2020, 1, 1))
    seed_task(pg_conn, pid, "Some task")
    _seed_influence(pg_conn, pid)

    result = orch_agent.run_scheduled_cycle(pg_conn, org_id, llm_client=_noop_llm(10))

    entry = result["projects"][pid]
    assert entry["status"]["data"]["overall_status"] == "off_track"
    assert entry["comms"]["outcome"] == "dispatched"
    draft_count = pg_conn.execute(
        "SELECT count(*) AS n FROM comms_drafts WHERE project_id = %s", (pid,)
    ).fetchone()
    assert draft_count["n"] == 1

    log_rows = _fetch_log(pg_conn, org_id, project_id=pid)
    assert not any(r["event_type"] == "scheduled_cycle_comms_cadence" for r in log_rows)
    assert any(r["event_type"] == "scheduled_cycle_comms" for r in log_rows)


def test_cadence_config_override_flips_outcome(pg_conn, org_id):
    _entitle_all(pg_conn, org_id)
    pid = seed_project(pg_conn, org_id, "Project A")
    seed_task(pg_conn, pid, "Some task", status="in_progress")
    _seed_influence(pg_conn, pid, level="medium")
    five_days_ago = datetime.now(timezone.utc) - timedelta(days=5)
    draft_row = pg_conn.execute(
        "INSERT INTO comms_drafts (project_id, org_id, audience, draft_text, approval_status, created_at) "
        "VALUES (%s, %s, 'internal_team', 'prior draft', 'draft', %s) RETURNING id",
        (pid, org_id, five_days_ago),
    ).fetchone()
    assert draft_row is not None

    # Default medium cadence is 7 days -- 5 elapsed days isn't due yet.
    result_default = orch_agent.run_scheduled_cycle(pg_conn, org_id, llm_client=_noop_llm(10))
    assert result_default["projects"][pid]["comms"]["outcome"] == "not_triggered"

    result_override = orch_agent.run_scheduled_cycle(
        pg_conn, org_id,
        config={"comms_cadence_days_by_influence": {"medium": 3}},
        llm_client=_noop_llm(10),
    )
    assert result_override["projects"][pid]["comms"]["outcome"] == "dispatched"
