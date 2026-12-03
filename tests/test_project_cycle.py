"""Phase B2: the change gates on each step of the project cycle, the comms dedupe, and the worker's
project_cycle job. The invariant everywhere: unchanged means zero LLM calls (FakeLLMClient raises if
asked for a response it was not scripted with, and its call log lets a test count calls)."""

import dataclasses
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from pmo_agents import agent_config
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.orchestrator_agent import agent as orchestrator
from pmo_agents.orchestrator_agent.agent import CycleGate, run_project_cycle
from pmo_agents.risk_agent.agent import run_risk_scan
from pmo_agents.status_agent import materiality
from pmo_agents.status_agent.agent import run_status_check
from pmo_agents.task_update_agent.agent import run_task_update_scan
from pmo_agents.worker.jobs import JobContext, PROJECT_CYCLE_MIN_ALLOWANCE, build_catalog
from pmo_agents.worker.runner import tick
from tests.fixtures.comms_fixtures import seed_comms_draft
from tests.fixtures.email_fixtures import FakeEmailSender
from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result
from tests.fixtures.portfolio_fixtures import seed_project
from tests.fixtures.risk_fixtures import seed_task_dependency
from tests.fixtures.status_fixtures import seed_comms, seed_milestone, seed_status_report, seed_task, seed_task_update
from tests.fixtures.worker_fixtures import T0, Clock, factory, open_test_transaction  # noqa: F401

SAVE_ONLY = [
    tool_call_result([("c1", "save_status_report", {"narrative_summary": "A narrative."})]),
    text_result("Done."),
]
NO_CALLS: list = []  # a FakeLLMClient with no script fails the test if anything asks it to respond


@pytest.fixture(autouse=True)
def _continuous_analysis(pg_conn):
    """These tests cover the 08:00 schedule, which is continuous analysis mode. Daily mode, where the
    cycles run inside the evening analysis window, is covered in test_analysis_window.py."""
    pg_conn.execute("ALTER TABLE orgs ALTER COLUMN analysis_mode SET DEFAULT 'continuous'")



def _calls(llm: FakeLLMClient) -> int:
    return len(llm.sent_messages_log)


def _report_count(conn, project_id) -> int:
    return conn.execute("SELECT count(*) AS c FROM status_reports WHERE project_id = %s", (project_id,)).fetchone()["c"]


# --- status: what counts as a material change --------------------------------------------------

def _result(status="at_risk", confidence="normal", citations=(), blockers=(), milestones=(), accomplishments=()):
    return (
        SimpleNamespace(overall_status=status, confidence=confidence, status_citations=list(citations)),
        SimpleNamespace(blockers=list(blockers), milestone_status=list(milestones), accomplishments=list(accomplishments)),
    )


def _prior(status="at_risk", confidence="normal", citations=(), blockers=(), milestones=(), age_days=1):
    return {
        "overall_status": status, "confidence": confidence, "status_citations": list(citations),
        "blockers": list(blockers), "milestone_status": list(milestones),
        "created_at": T0 - timedelta(days=age_days),
    }


@pytest.mark.parametrize("staleness, expected", [(14, 7), (60, 7), (6, 3), (1, 1), (0, 1)])
def test_the_heartbeat_is_at_most_a_week_and_half_the_staleness_threshold(staleness, expected):
    assert materiality.heartbeat_days(staleness) == expected


def test_a_project_with_no_report_always_gets_one():
    assert materiality.material_changes(None, *_result(), T0, 7) == ["first report"]


def test_an_identical_result_is_not_material():
    assert materiality.material_changes(_prior(), *_result(), T0, 7) == []


def test_counts_that_tick_up_daily_do_not_count_as_a_change():
    prior = _prior(citations=["Task 'A' has been blocked for 6 days"])
    fresh = _result(citations=["Task 'A' has been blocked for 7 days"])

    assert materiality.material_changes(prior, *fresh, T0, 7) == []


def test_a_newly_cited_item_is_a_change():
    prior = _prior(citations=["Task 'A' has been blocked for 6 days"])
    fresh = _result(citations=["Task 'A' has been blocked for 7 days", "Task 'B' has been blocked for 2 days"])

    assert materiality.material_changes(prior, *fresh, T0, 7) == ["citations changed"]


def test_each_kind_of_change_is_reported_by_name():
    blocker = {"item_type": "task", "item_id": "t1"}
    milestone = {"id": "m1", "status": "planned"}

    assert materiality.material_changes(_prior(), *_result(status="off_track"), T0, 7) == ["status at_risk -> off_track"]
    assert materiality.material_changes(_prior(), *_result(confidence="low"), T0, 7) == ["confidence changed"]
    assert materiality.material_changes(_prior(), *_result(blockers=[blocker]), T0, 7) == ["blockers changed"]
    assert materiality.material_changes(_prior(blockers=[blocker]), *_result(), T0, 7) == ["blockers changed"]
    assert materiality.material_changes(
        _prior(milestones=[milestone]), *_result(milestones=[{"id": "m1", "status": "completed"}]), T0, 7,
    ) == ["milestone status changed"]
    assert materiality.material_changes(_prior(), *_result(accomplishments=[{"task_id": "t1"}]), T0, 7) == ["new accomplishments"]


def test_a_blocker_aging_is_not_a_change_but_a_due_heartbeat_is():
    blocker = {"item_type": "task", "item_id": "t1", "age_days": 3}
    aged = {"item_type": "task", "item_id": "t1", "age_days": 4}

    assert materiality.material_changes(_prior(blockers=[blocker]), *_result(blockers=[aged]), T0, 7) == []
    (reason,) = materiality.material_changes(_prior(age_days=7), *_result(), T0, 7)
    assert reason.startswith("heartbeat")


# --- status: through the real agent --------------------------------------------------------------

@pytest.fixture()
def status_project(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "status")
    project_id = seed_project(pg_conn, org_id, "Atlas")
    seed_task(pg_conn, project_id, "Build it", created_at=datetime.now(timezone.utc))
    return project_id


def test_an_unchanged_project_costs_no_llm_call_and_writes_no_report(pg_conn, org_id, status_project):
    first = run_status_check(pg_conn, org_id, status_project, llm_client=FakeLLMClient(SAVE_ONLY), only_if_material=True)
    quiet = FakeLLMClient(NO_CALLS)

    second = run_status_check(pg_conn, org_id, status_project, llm_client=quiet, only_if_material=True)

    assert _calls(quiet) == 0
    assert _report_count(pg_conn, status_project) == 1
    assert second["skipped"] == "unchanged"
    assert (second["status_report_id"], second["overall_status"]) == (first["status_report_id"], first["overall_status"])


def test_the_first_ever_gated_run_still_writes_a_report(pg_conn, org_id, status_project):
    llm = FakeLLMClient(SAVE_ONLY)

    result = run_status_check(pg_conn, org_id, status_project, llm_client=llm, only_if_material=True)

    assert "skipped" not in result and _report_count(pg_conn, status_project) == 1


def test_a_material_change_is_saved_with_a_new_report(pg_conn, org_id, status_project):
    run_status_check(pg_conn, org_id, status_project, llm_client=FakeLLMClient(SAVE_ONLY), only_if_material=True)
    seed_milestone(pg_conn, status_project, "Launch", target_date=date(2020, 1, 1))  # long overdue

    result = run_status_check(pg_conn, org_id, status_project, llm_client=FakeLLMClient(SAVE_ONLY), only_if_material=True)

    assert result["overall_status"] == "off_track" and "skipped" not in result
    assert _report_count(pg_conn, status_project) == 2


def test_an_unchanged_project_still_gets_a_heartbeat_report_before_portfolio_calls_it_stale(pg_conn, org_id, status_project):
    run_status_check(pg_conn, org_id, status_project, llm_client=FakeLLMClient(SAVE_ONLY), only_if_material=True)
    pg_conn.execute("UPDATE status_reports SET created_at = now() - interval '8 days' WHERE project_id = %s", (status_project,))

    result = run_status_check(pg_conn, org_id, status_project, llm_client=FakeLLMClient(SAVE_ONLY), only_if_material=True)

    assert "skipped" not in result and _report_count(pg_conn, status_project) == 2


def test_a_lower_staleness_threshold_brings_the_heartbeat_forward(pg_conn, org_id, status_project):
    agent_config.set_config(pg_conn, "portfolio", "rubric_thresholds", {"status_staleness_days": 4}, org_id=org_id)
    run_status_check(pg_conn, org_id, status_project, llm_client=FakeLLMClient(SAVE_ONLY), only_if_material=True)
    pg_conn.execute("UPDATE status_reports SET created_at = now() - interval '2 days' WHERE project_id = %s", (status_project,))

    result = run_status_check(pg_conn, org_id, status_project, llm_client=FakeLLMClient(SAVE_ONLY), only_if_material=True)

    assert "skipped" not in result  # heartbeat is 2 days, not 7


def test_without_the_gate_a_status_run_always_saves(pg_conn, org_id, status_project):
    """A person asking for a status (or the scheduled-cycle CLI) always gets a fresh report."""
    run_status_check(pg_conn, org_id, status_project, llm_client=FakeLLMClient(SAVE_ONLY))
    run_status_check(pg_conn, org_id, status_project, llm_client=FakeLLMClient(SAVE_ONLY))

    assert _report_count(pg_conn, status_project) == 2


# --- risk ---------------------------------------------------------------------------------------

@pytest.fixture()
def risk_project(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "risk")
    project_id = seed_project(pg_conn, org_id, "Atlas")
    due = date.today() - timedelta(days=10)
    a = seed_task(pg_conn, project_id, "A", status="in_progress", due_date=due)
    b = seed_task(pg_conn, project_id, "B", status="in_progress", due_date=due)
    seed_task_dependency(pg_conn, b, a)
    return project_id


def _issues(conn, project_id):
    return conn.execute(
        "SELECT issue_key, issue_description, suggested_action FROM issue_log WHERE project_id = %s ORDER BY issue_key",
        (project_id,),
    ).fetchall()


def _first_scan_with_a_suggested_action(conn, org_id, project_id):
    run_risk_scan(conn, org_id, project_id, llm_client=FakeLLMClient([text_result("ok")]), only_if_new=True)
    (issue,) = _issues(conn, project_id)
    conn.execute("UPDATE issue_log SET suggested_action = 'Escalate to the vendor' WHERE project_id = %s", (project_id,))
    return issue


def test_findings_the_last_scan_already_wrote_cost_no_llm_call(pg_conn, org_id, risk_project):
    _first_scan_with_a_suggested_action(pg_conn, org_id, risk_project)
    quiet = FakeLLMClient(NO_CALLS)

    result = run_risk_scan(pg_conn, org_id, risk_project, llm_client=quiet, only_if_new=True)

    assert _calls(quiet) == 0 and result["issue_count"] == 1
    assert [i["suggested_action"] for i in _issues(pg_conn, risk_project)] == ["Escalate to the vendor"]


def test_the_first_scan_of_a_finding_asks_the_llm(pg_conn, org_id, risk_project):
    llm = FakeLLMClient([text_result("ok")])

    run_risk_scan(pg_conn, org_id, risk_project, llm_client=llm, only_if_new=True)

    assert _calls(llm) == 1


def test_only_the_new_finding_is_put_to_the_llm(pg_conn, org_id, risk_project):
    known = _first_scan_with_a_suggested_action(pg_conn, org_id, risk_project)
    due = date.today() - timedelta(days=10)
    c = seed_task(pg_conn, risk_project, "C", status="in_progress", due_date=due)
    d = seed_task(pg_conn, risk_project, "D", status="in_progress", due_date=due)
    seed_task_dependency(pg_conn, d, c)
    llm = FakeLLMClient([text_result("ok")])

    run_risk_scan(pg_conn, org_id, risk_project, llm_client=llm, only_if_new=True)

    assert _calls(llm) == 1
    shown = llm.sent_messages_log[0][0]["content"]
    assert known["issue_key"] not in shown and len(_issues(pg_conn, risk_project)) == 2


def test_a_finding_that_changes_severity_is_put_to_the_llm_again(pg_conn, org_id, risk_project):
    known = _first_scan_with_a_suggested_action(pg_conn, org_id, risk_project)
    pg_conn.execute("UPDATE issue_log SET severity = 'low' WHERE project_id = %s", (risk_project,))
    llm = FakeLLMClient([text_result("ok")])

    run_risk_scan(pg_conn, org_id, risk_project, llm_client=llm, only_if_new=True)

    assert _calls(llm) == 1 and known["issue_key"] in llm.sent_messages_log[0][0]["content"]


def test_a_resolved_finding_that_comes_back_is_treated_as_new(pg_conn, org_id, risk_project):
    _first_scan_with_a_suggested_action(pg_conn, org_id, risk_project)
    pg_conn.execute("UPDATE issue_log SET status = 'resolved' WHERE project_id = %s", (risk_project,))
    llm = FakeLLMClient([text_result("ok")])

    run_risk_scan(pg_conn, org_id, risk_project, llm_client=llm, only_if_new=True)

    assert _calls(llm) == 1


def test_without_the_gate_a_risk_scan_always_asks_the_llm(pg_conn, org_id, risk_project):
    _first_scan_with_a_suggested_action(pg_conn, org_id, risk_project)
    llm = FakeLLMClient([text_result("ok")])

    run_risk_scan(pg_conn, org_id, risk_project, llm_client=llm)

    assert _calls(llm) == 1


# --- task updates -------------------------------------------------------------------------------

@pytest.fixture()
def task_project(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "task_updates")
    project_id = seed_project(pg_conn, org_id, "Atlas")
    task_id = seed_task(pg_conn, project_id, "Ship widget", status="in_progress")
    seed_task_update(pg_conn, task_id, "Deployed to production.", created_at=T0 - timedelta(days=2))
    return project_id


def test_a_project_with_no_new_evidence_costs_no_llm_call(pg_conn, org_id, task_project):
    quiet = FakeLLMClient(NO_CALLS)

    result = run_task_update_scan(pg_conn, org_id, task_project, llm_client=quiet, only_evidence_since=T0 - timedelta(days=1))

    assert _calls(quiet) == 0 and result["skipped"] == "no_new_evidence"


def test_a_task_update_newer_than_the_watermark_is_reviewed(pg_conn, org_id, task_project):
    llm = FakeLLMClient([text_result("Reviewed.")])

    run_task_update_scan(pg_conn, org_id, task_project, llm_client=llm, only_evidence_since=T0 - timedelta(days=3))

    assert _calls(llm) == 1


def test_new_comms_count_as_evidence(pg_conn, org_id, task_project):
    seed_comms(pg_conn, task_project, "Ship widget is done.", created_at=T0)
    llm = FakeLLMClient([text_result("Reviewed.")])

    run_task_update_scan(pg_conn, org_id, task_project, llm_client=llm, only_evidence_since=T0 - timedelta(hours=1))

    assert _calls(llm) == 1


def test_a_manual_task_update_scan_always_reviews(pg_conn, org_id, task_project):
    llm = FakeLLMClient([text_result("Reviewed.")])

    run_task_update_scan(pg_conn, org_id, task_project, llm_client=llm)

    assert _calls(llm) == 1


# --- comms: when the cycle drafts ---------------------------------------------------------------

class _CommsSpy:
    def __init__(self):
        self.calls: list[tuple] = []

    def __call__(self, conn, org_id, source_refs, audience, **kwargs):
        self.calls.append((source_refs, audience))
        return {"drafted": True}


def _cycle_with_status(monkeypatch, conn, org_id, project_id, status_result, gate=True):
    """One project cycle whose Status step returns `status_result` and whose Comms step is a spy."""
    spy = _CommsSpy()
    monkeypatch.setattr(orchestrator, "run_status_check", lambda conn, org_id, pid, **kw: status_result)
    monkeypatch.setattr(orchestrator, "run_comms_draft", spy)
    entry = run_project_cycle(
        conn, org_id, project_id, email_sender=FakeEmailSender(),
        gate=CycleGate(task_updates_since=T0) if gate else None,
    )
    return spy, entry


@pytest.fixture()
def cycle_project(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "status")
    grant_entitlement(pg_conn, org_id, "comms")
    return seed_project(pg_conn, org_id, "Atlas")


def _status(overall, skipped=None):
    return {"overall_status": overall, "status_report_id": "r1", **({"skipped": skipped} if skipped else {})}


def test_a_project_that_stays_at_risk_is_not_drafted_about_again(pg_conn, org_id, cycle_project, monkeypatch):
    seed_status_report(pg_conn, cycle_project, "at_risk")

    spy, entry = _cycle_with_status(monkeypatch, pg_conn, org_id, cycle_project, _status("at_risk", skipped="unchanged"))

    assert spy.calls == [] and entry["comms"]["outcome"] == "not_triggered"


def test_a_status_that_freshly_got_worse_is_drafted_about(pg_conn, org_id, cycle_project, monkeypatch):
    seed_status_report(pg_conn, cycle_project, "on_track")

    spy, _ = _cycle_with_status(monkeypatch, pg_conn, org_id, cycle_project, _status("at_risk"))

    assert [audience for _, audience in spy.calls] == ["internal_team"]


def test_a_freshly_saved_status_that_did_not_get_worse_is_not_drafted_about(pg_conn, org_id, cycle_project, monkeypatch):
    seed_status_report(pg_conn, cycle_project, "off_track")

    spy, _ = _cycle_with_status(monkeypatch, pg_conn, org_id, cycle_project, _status("at_risk"))

    assert spy.calls == []


def test_the_first_report_of_a_project_already_at_risk_is_drafted_about(pg_conn, org_id, cycle_project, monkeypatch):
    spy, _ = _cycle_with_status(monkeypatch, pg_conn, org_id, cycle_project, _status("off_track"))

    assert [audience for _, audience in spy.calls] == ["escalation"]


def test_no_draft_is_added_while_one_for_the_same_audience_is_unreviewed(pg_conn, org_id, cycle_project, monkeypatch):
    seed_comms_draft(pg_conn, project_id=cycle_project, org_id=org_id, audience="escalation")

    spy, entry = _cycle_with_status(monkeypatch, pg_conn, org_id, cycle_project, _status("off_track"))

    assert spy.calls == [] and entry["comms"]["outcome"] == "skipped_unreviewed_draft"


def test_a_reviewed_draft_does_not_block_a_new_one_and_neither_does_another_audience(pg_conn, org_id, cycle_project, monkeypatch):
    seed_comms_draft(pg_conn, project_id=cycle_project, org_id=org_id, audience="escalation", approval_status="approved")
    seed_comms_draft(pg_conn, project_id=cycle_project, org_id=org_id, audience="executive")

    spy, _ = _cycle_with_status(monkeypatch, pg_conn, org_id, cycle_project, _status("off_track"))

    assert [audience for _, audience in spy.calls] == ["escalation"]


def test_the_scheduled_cycle_cli_path_is_not_gated(pg_conn, org_id, cycle_project, monkeypatch):
    """A person running scheduled-cycle by hand still gets the historical behaviour: a draft for a
    project that is at risk, even one that already has an unreviewed draft."""
    seed_comms_draft(pg_conn, project_id=cycle_project, org_id=org_id, audience="internal_team")

    spy, _ = _cycle_with_status(monkeypatch, pg_conn, org_id, cycle_project, _status("at_risk", skipped="unchanged"), gate=False)

    assert [audience for _, audience in spy.calls] == ["internal_team"]


# --- the worker's project_cycle job -------------------------------------------------------------

def _job():
    return next(spec for spec in build_catalog() if spec.name == "project_cycle")


def _scopes(conn) -> dict:
    return {scope.key: scope for scope in _job().list_scopes(conn)}


def _run(conn, ctx, clock):
    return tick([_job()], dataclasses.replace(ctx, clock=clock, email_sender=FakeEmailSender()), factory(conn), clock)


def _runs(conn):
    return conn.execute("SELECT status, result FROM job_runs WHERE job_name = 'project_cycle' ORDER BY started_at").fetchall()


def test_the_cycle_covers_finalized_projects_of_entitled_orgs_with_automation_on(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "status")
    finalized = seed_project(pg_conn, org_id, "Atlas")
    seed_project(pg_conn, org_id, "Still in intake", status="draft")

    assert set(_scopes(pg_conn)) == {finalized}

    pg_conn.execute("UPDATE orgs SET automation_enabled = false WHERE id = %s", (org_id,))
    assert _scopes(pg_conn) == {}


def test_an_org_entitled_to_none_of_the_cycles_agents_is_not_scheduled(pg_conn, org_id):
    seed_project(pg_conn, org_id, "Atlas")
    grant_entitlement(pg_conn, org_id, "portfolio")  # not part of the project cycle

    assert _scopes(pg_conn) == {}


def test_the_cycle_runs_at_eight_in_the_orgs_own_timezone(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "status")
    project_id = seed_project(pg_conn, org_id, "Atlas")
    pg_conn.execute("UPDATE orgs SET timezone = 'America/Denver' WHERE id = %s", (org_id,))
    clock = Clock(datetime(2026, 9, 20, 13, 0, tzinfo=timezone.utc))  # 07:00 in Denver
    ctx = JobContext(llm_client=FakeLLMClient(SAVE_ONLY))

    assert _scopes(pg_conn)[project_id].timezone == "America/Denver"
    assert _run(pg_conn, ctx, clock)[0].status == "succeeded"  # the first ever run is due at once
    clock.advance(hours=2)  # 09:00 in Denver: 08:00 local has passed since that run. (In UTC 08:00 had
    assert _run(pg_conn, ctx, clock)[0].status == "succeeded"  # already passed, so this is the timezone at work.)
    clock.advance(hours=22)  # 07:00 the next morning in Denver: not yet 08:00 local
    assert _run(pg_conn, ctx, clock)[0].status == "not_due"
    clock.advance(hours=2)  # 09:00
    assert _run(pg_conn, ctx, clock)[0].status == "succeeded"


def test_an_unchanged_project_costs_no_llm_calls_on_the_next_daily_run(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "status")
    project_id = seed_project(pg_conn, org_id, "Atlas")
    seed_task(pg_conn, project_id, "Build it", created_at=datetime.now(timezone.utc))
    clock = Clock()
    llm = FakeLLMClient(SAVE_ONLY)
    ctx = JobContext(llm_client=llm)

    _run(pg_conn, ctx, clock)
    clock.advance(days=1)
    _run(pg_conn, ctx, clock)  # the fake has nothing left to say: any LLM call would fail the run

    first, second = _runs(pg_conn)
    assert (first["status"], first["result"]["status"], first["result"]["llm"]["calls"]) == ("succeeded", "dispatched", 2)
    assert (second["status"], second["result"]["status_skipped"], second["result"]["llm"]["calls"]) == ("succeeded", "unchanged", 0)
    assert _report_count(pg_conn, project_id) == 1


def test_a_project_whose_status_changed_is_reported_again(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "status")
    project_id = seed_project(pg_conn, org_id, "Atlas")
    seed_task(pg_conn, project_id, "Build it", created_at=datetime.now(timezone.utc))
    clock = Clock()
    llm = FakeLLMClient(SAVE_ONLY + SAVE_ONLY)
    ctx = JobContext(llm_client=llm)

    _run(pg_conn, ctx, clock)
    seed_milestone(pg_conn, project_id, "Launch", target_date=date(2020, 1, 1))
    clock.advance(days=1)
    _run(pg_conn, ctx, clock)

    assert _report_count(pg_conn, project_id) == 2
    assert "status_skipped" not in _runs(pg_conn)[1]["result"]


def test_an_org_that_has_spent_its_allowance_skips_the_cycle_without_calling_the_llm(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "status")
    project_id = seed_project(pg_conn, org_id, "Atlas")
    agent_config.set_config(
        pg_conn, "worker", "limits", {"llm_calls_per_24h": PROJECT_CYCLE_MIN_ALLOWANCE - 1}, org_id=org_id,
    )
    quiet = FakeLLMClient(NO_CALLS)

    outcomes = _run(pg_conn, JobContext(llm_client=quiet), Clock())

    assert (outcomes[0].status, _calls(quiet)) == ("succeeded", 0)
    assert _runs(pg_conn)[0]["result"] == {"skipped": "llm_cap", "limit": PROJECT_CYCLE_MIN_ALLOWANCE - 1}
    assert _report_count(pg_conn, project_id) == 0


def test_one_projects_failure_does_not_stop_the_next(pg_conn, org_id, monkeypatch):
    grant_entitlement(pg_conn, org_id, "status")
    broken = seed_project(pg_conn, org_id, "Broken")
    fine = seed_project(pg_conn, org_id, "Fine")
    seed_task(pg_conn, fine, "Build it", created_at=datetime.now(timezone.utc))
    real = orchestrator.run_status_check

    def flaky(conn, org_id, project_id, **kwargs):
        if project_id == broken:
            raise RuntimeError("boom")
        return real(conn, org_id, project_id, **kwargs)

    monkeypatch.setattr(orchestrator, "run_status_check", flaky)

    outcomes = _run(pg_conn, JobContext(llm_client=FakeLLMClient(SAVE_ONLY)), Clock())

    assert sorted(o.status for o in outcomes) == ["succeeded", "succeeded"]  # a step's failure is recorded, not fatal
    runs = {r["result"]["status"] for r in _runs(pg_conn)}
    assert runs == {"failed", "dispatched"}
    assert _report_count(pg_conn, fine) == 1 and _report_count(pg_conn, broken) == 0
