"""Phase B3: the portfolio rollup and digests in the background worker. As in test_project_cycle.py,
the invariant is that nothing which has not changed costs an LLM call: FakeLLMClient raises if asked
for a response it was not scripted with, and its call log lets a test count calls."""

import dataclasses
from datetime import date, datetime, timedelta, timezone

import pytest

from pmo_agents import agent_config
from pmo_agents.digest.agent import run_digest_generation
from pmo_agents.digest.tools import fetch_status_changes_batch, has_content
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.orchestrator_agent import agent as orchestrator
from pmo_agents.portfolio_agent import materiality
from pmo_agents.portfolio_agent.agent import run_portfolio_rollup
from pmo_agents.worker.jobs import JobContext, SINGLE_AGENT_MIN_ALLOWANCE, build_catalog
from pmo_agents.worker.runner import tick
from tests.fixtures.comms_fixtures import seed_comms_draft
from tests.fixtures.email_fixtures import FakeEmailSender
from tests.fixtures.personas import FakeLLMClient, text_result
from tests.fixtures.portfolio_fixtures import seed_project
from tests.fixtures.status_fixtures import seed_status_report
from tests.fixtures.worker_fixtures import T0, Clock, factory, open_test_transaction  # noqa: F401

ONE_REPLY = [text_result("Noted.")]  # the model just replies: the agent saves its deterministic fallback
NO_CALLS: list = []


@pytest.fixture(autouse=True)
def _continuous_analysis(pg_conn):
    """These tests cover the 08:00 schedule, which is continuous analysis mode. Daily mode, where the
    cycles run inside the evening analysis window, is covered in test_analysis_window.py."""
    pg_conn.execute("ALTER TABLE orgs ALTER COLUMN analysis_mode SET DEFAULT 'continuous'")



def _calls(llm: FakeLLMClient) -> int:
    return len(llm.sent_messages_log)


# --- portfolio: what counts as a material change ------------------------------------------------

def _health(**counts):
    base = {b: {"count": 0, "pct": 0.0} for b in ("on_track", "at_risk", "off_track")}
    for bucket, n in counts.items():
        base[bucket] = {"count": n, "pct": 0.0}
    return {**base, "total_projects": sum(counts.values())}


def _prior(health=None, attention=None, groups=None, budget=None, age_days=1):
    return {
        "portfolio_health": health or _health(on_track=2), "attention_needed": attention or [],
        "top_risks": groups or [], "budget_rollup": budget or {"available": False},
        "created_at": T0 - timedelta(days=age_days),
    }


def _fresh(prior_like):
    return (prior_like["portfolio_health"], prior_like["attention_needed"], prior_like["top_risks"], prior_like["budget_rollup"])


def test_a_first_rollup_is_always_saved():
    assert materiality.material_changes(None, *_fresh(_prior()), T0) == ["first report"]


def test_an_identical_rollup_is_not_material():
    prior = _prior(attention=[{"project_id": "p1", "score": 30.0}], groups=[{"group_key": "g", "severity": "high"}])

    assert materiality.material_changes(prior, *_fresh(prior), T0) == []


def test_percentages_and_narrative_are_not_compared_only_counts_scores_and_severities():
    prior = _prior(attention=[{"project_id": "p1", "score": 30.0, "reason_summary": "Written by the model"}])
    fresh_attention = [{"project_id": "p1", "score": 30.0, "reasons": ["off_track (weight 30)"]}]

    assert materiality.material_changes(prior, prior["portfolio_health"], fresh_attention, [], {"available": False}, T0) == []


def test_each_kind_of_change_is_reported_by_name():
    base = _prior(attention=[{"project_id": "p1", "score": 30.0}], groups=[{"group_key": "g", "severity": "high"}])

    def changed(**overrides):
        fresh = {**base, **overrides}
        return materiality.material_changes(base, *_fresh(fresh), T0)

    assert changed(portfolio_health=_health(on_track=1, off_track=1)) == ["project health changed"]
    assert changed(attention_needed=[{"project_id": "p1", "score": 45.0}]) == ["attention ranking changed"]
    assert changed(attention_needed=[{"project_id": "p2", "score": 30.0}]) == ["attention ranking changed"]
    assert changed(top_risks=[{"group_key": "g", "severity": "critical"}]) == ["top risks changed"]
    assert changed(budget_rollup={"available": True, "total_spend": 5}) == ["budget changed"]


def test_a_dated_budget_compares_equal_to_its_stored_form():
    stored = _prior(budget={"as_of": "2026-09-20"})

    assert materiality.material_changes(stored, stored["portfolio_health"], [], [], {"as_of": date(2026, 9, 20)}, T0) == []


def test_an_unchanged_rollup_is_saved_again_after_a_week():
    prior = _prior(age_days=7)

    (reason,) = materiality.material_changes(prior, *_fresh(prior), T0)
    assert reason.startswith("heartbeat")


# --- portfolio: through the real agent ----------------------------------------------------------

@pytest.fixture()
def portfolio_org(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "portfolio")
    project_id = seed_project(pg_conn, org_id, "Atlas")
    seed_status_report(pg_conn, project_id, "off_track")
    return org_id


def _report_count(conn, org_id) -> int:
    return conn.execute("SELECT count(*) AS c FROM portfolio_reports WHERE org_id = %s", (org_id,)).fetchone()["c"]


def test_an_unchanged_org_costs_no_llm_call_and_writes_no_rollup(pg_conn, portfolio_org):
    first = run_portfolio_rollup(pg_conn, portfolio_org, llm_client=FakeLLMClient(ONE_REPLY), only_if_material=True)
    quiet = FakeLLMClient(NO_CALLS)

    second = run_portfolio_rollup(pg_conn, portfolio_org, llm_client=quiet, only_if_material=True)

    assert _calls(quiet) == 0 and _report_count(pg_conn, portfolio_org) == 1
    assert second["skipped"] == "unchanged" and second["portfolio_report_id"] == first["portfolio_report_id"]


def test_a_changed_project_is_rolled_up_again(pg_conn, portfolio_org):
    run_portfolio_rollup(pg_conn, portfolio_org, llm_client=FakeLLMClient(ONE_REPLY), only_if_material=True)
    seed_status_report(pg_conn, seed_project(pg_conn, portfolio_org, "Borealis"), "on_track")

    result = run_portfolio_rollup(pg_conn, portfolio_org, llm_client=FakeLLMClient(ONE_REPLY), only_if_material=True)

    assert "skipped" not in result and _report_count(pg_conn, portfolio_org) == 2


def test_the_rollup_heartbeat_saves_an_unchanged_one_after_a_week(pg_conn, portfolio_org):
    run_portfolio_rollup(pg_conn, portfolio_org, llm_client=FakeLLMClient(ONE_REPLY), only_if_material=True)
    pg_conn.execute("UPDATE portfolio_reports SET created_at = now() - interval '8 days' WHERE org_id = %s", (portfolio_org,))

    result = run_portfolio_rollup(pg_conn, portfolio_org, llm_client=FakeLLMClient(ONE_REPLY), only_if_material=True)

    assert "skipped" not in result and _report_count(pg_conn, portfolio_org) == 2


def test_without_the_gate_a_rollup_always_saves(pg_conn, portfolio_org):
    run_portfolio_rollup(pg_conn, portfolio_org, llm_client=FakeLLMClient(ONE_REPLY))
    run_portfolio_rollup(pg_conn, portfolio_org, llm_client=FakeLLMClient(ONE_REPLY))

    assert _report_count(pg_conn, portfolio_org) == 2


# --- digests: what counts as something to report ------------------------------------------------

@pytest.fixture()
def digest_org(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "digest")
    return org_id


def test_a_status_that_did_not_change_is_not_news_but_a_new_project_or_a_change_is(pg_conn, org_id):
    since = datetime.now(timezone.utc) - timedelta(days=1)
    steady = seed_project(pg_conn, org_id, "Steady")
    worse = seed_project(pg_conn, org_id, "Worse")
    fresh = seed_project(pg_conn, org_id, "Fresh")
    long_ago = datetime.now(timezone.utc) - timedelta(days=5)
    for pid in (steady, worse):
        seed_status_report(pg_conn, pid, "on_track", created_at=long_ago)
    seed_status_report(pg_conn, steady, "on_track")  # a heartbeat: same status again
    seed_status_report(pg_conn, worse, "at_risk")
    seed_status_report(pg_conn, fresh, "on_track")  # its first report

    changes = fetch_status_changes_batch(pg_conn, [steady, worse, fresh], since)

    assert changes == {
        worse: {"previous": "on_track", "current": "at_risk"},
        fresh: {"previous": None, "current": "on_track"},
    }


def test_has_content_needs_a_status_change_risk_issue_or_task_update():
    assert has_content({}, {"p": []}, {"p": []}, {"p": []}) is False
    assert has_content({"p": {}}, {}, {}, {}) is True
    assert has_content({}, {"p": [{"x": 1}]}, {}, {}) is True
    assert has_content({}, {}, {"p": [{"x": 1}]}, {}) is True
    assert has_content({}, {}, {}, {"p": [{"x": 1}]}) is True


def test_a_quiet_period_produces_no_digest_no_llm_call_and_no_email(pg_conn, digest_org):
    seed_project(pg_conn, digest_org, "Atlas")
    quiet, mail = FakeLLMClient(NO_CALLS), FakeEmailSender()

    result = run_digest_generation(pg_conn, digest_org, "daily", llm_client=quiet, email_sender=mail, only_if_changed=True)

    assert result["skipped"] == "nothing_changed" and result["notification_id"] is None
    assert _calls(quiet) == 0 and mail.sent == []
    assert pg_conn.execute("SELECT count(*) AS c FROM notifications WHERE org_id = %s AND kind = 'digest'", (digest_org,)).fetchone()["c"] == 0


def test_a_period_with_a_change_produces_a_digest_and_an_email(pg_conn, digest_org):
    seed_status_report(pg_conn, seed_project(pg_conn, digest_org, "Atlas"), "at_risk")
    llm, mail = FakeLLMClient(ONE_REPLY), FakeEmailSender()

    result = run_digest_generation(pg_conn, digest_org, "daily", llm_client=llm, email_sender=mail, only_if_changed=True)

    assert result["notification_id"] is not None and "skipped" not in result
    assert len(mail.sent) == 1
    assert "Status changed this period: no earlier report -> at_risk" in llm.sent_messages_log[0][0]["content"]


def test_a_skipped_digest_leaves_the_next_one_to_cover_the_gap(pg_conn, digest_org):
    """Nothing is saved for a quiet period, so the watermark does not move."""
    project_id = seed_project(pg_conn, digest_org, "Atlas")
    mail = FakeEmailSender()
    run_digest_generation(pg_conn, digest_org, "weekly", llm_client=FakeLLMClient(ONE_REPLY), email_sender=mail)
    (first,) = pg_conn.execute("SELECT period_end FROM notifications WHERE org_id = %s AND kind = 'digest'", (digest_org,)).fetchall()

    quiet = run_digest_generation(pg_conn, digest_org, "weekly", llm_client=FakeLLMClient(NO_CALLS), email_sender=mail, only_if_changed=True)
    seed_status_report(pg_conn, project_id, "at_risk")
    run_digest_generation(pg_conn, digest_org, "weekly", llm_client=FakeLLMClient(ONE_REPLY), email_sender=mail, only_if_changed=True)

    assert quiet["skipped"] == "nothing_changed"
    rows = pg_conn.execute(
        "SELECT period_start FROM notifications WHERE org_id = %s AND kind = 'digest'",
        (digest_org,),
    ).fetchall()
    # PostgreSQL now() is transaction-scoped, so digests created in one test transaction can have
    # identical created_at values. Do not depend on tie ordering; verify that the later digest
    # actually reused the earlier digest's period_end as its watermark.
    assert len(rows) == 2
    assert first["period_end"] in {row["period_start"] for row in rows}


def test_without_the_gate_a_digest_is_always_generated(pg_conn, digest_org):
    seed_project(pg_conn, digest_org, "Atlas")

    result = run_digest_generation(pg_conn, digest_org, "daily", llm_client=FakeLLMClient(ONE_REPLY), email_sender=FakeEmailSender())

    assert result["notification_id"] is not None


# --- the worker jobs ----------------------------------------------------------------------------

def _job(name):
    return next(spec for spec in build_catalog() if spec.name == name)


def _run(conn, name, ctx, clock):
    return tick([_job(name)], dataclasses.replace(ctx, clock=clock, email_sender=FakeEmailSender()), factory(conn), clock)


def _runs(conn, name):
    return conn.execute("SELECT status, result FROM job_runs WHERE job_name = %s ORDER BY started_at", (name,)).fetchall()


def test_the_portfolio_and_digest_jobs_cover_entitled_orgs_that_have_a_finalized_project(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "portfolio")
    grant_entitlement(pg_conn, org_id, "digest")
    seed_project(pg_conn, org_id, "Still in intake", status="draft")
    for name in ("portfolio_cycle", "digest_daily", "digest_weekly", "digest_monthly"):
        assert _job(name).list_scopes(pg_conn) == []  # nothing finalized to report on yet

    seed_project(pg_conn, org_id, "Atlas")
    for name in ("portfolio_cycle", "digest_daily", "digest_weekly", "digest_monthly"):
        assert [s.key for s in _job(name).list_scopes(pg_conn)] == [org_id]

    pg_conn.execute("UPDATE orgs SET automation_enabled = false WHERE id = %s", (org_id,))
    assert all(_job(n).list_scopes(pg_conn) == [] for n in ("portfolio_cycle", "digest_daily"))


def test_each_job_needs_its_own_entitlement(pg_conn, org_id):
    seed_project(pg_conn, org_id, "Atlas")
    grant_entitlement(pg_conn, org_id, "digest")

    assert _job("portfolio_cycle").list_scopes(pg_conn) == []
    assert len(_job("digest_daily").list_scopes(pg_conn)) == 1


def test_an_unchanged_org_costs_no_llm_calls_on_the_next_daily_portfolio_run(pg_conn, portfolio_org):
    clock = Clock()
    ctx = JobContext(llm_client=FakeLLMClient(ONE_REPLY))

    _run(pg_conn, "portfolio_cycle", ctx, clock)
    clock.advance(days=1)
    _run(pg_conn, "portfolio_cycle", ctx, clock)  # nothing left in the script: any LLM call would fail the run

    first, second = _runs(pg_conn, "portfolio_cycle")
    assert (first["status"], first["result"]["llm"]["calls"]) == ("succeeded", 1)
    assert (second["status"], second["result"]["skipped"], second["result"]["llm"]["calls"]) == ("succeeded", "unchanged", 0)
    assert _report_count(pg_conn, portfolio_org) == 1


class _CommsSpy:
    def __init__(self):
        self.calls = []

    def __call__(self, conn, org_id, source_refs, audience, **kwargs):
        self.calls.append((source_refs, audience))
        return {"drafted": True}


@pytest.fixture()
def portfolio_comms_org(pg_conn, portfolio_org, monkeypatch):
    grant_entitlement(pg_conn, portfolio_org, "comms")
    agent_config.set_config(pg_conn, "comms", "portfolio_cadence", {"cadence_days": 1}, org_id=portfolio_org)
    spy = _CommsSpy()
    monkeypatch.setattr(orchestrator, "run_comms_draft", spy)
    return portfolio_org, spy


def _old_unreviewed_draft(conn, org_id, as_of=None):
    """An org-level draft nobody has reviewed, old enough that the cadence is due again. Backdated
    3 days from `as_of` when given, else from the database's own real now() -- a test that runs a
    job against a fixed fake Clock (T0, not the real wall clock) must pass as_of=T0, or the gap
    between T0 and the ever-advancing real wall clock can shrink "3 days old, relative to real
    now()" to less than a day before T0, making the draft look newer than it should to that job."""
    draft_id = seed_comms_draft(conn, org_id=org_id, audience="executive")
    if as_of is None:
        conn.execute("UPDATE comms_drafts SET created_at = now() - interval '3 days' WHERE id = %s", (draft_id,))
    else:
        conn.execute("UPDATE comms_drafts SET created_at = %s WHERE id = %s", (as_of - timedelta(days=3), draft_id))


def test_portfolio_comms_are_drafted_after_a_changed_rollup_and_not_after_an_unchanged_one(pg_conn, portfolio_comms_org):
    org_id, spy = portfolio_comms_org
    clock = Clock()
    ctx = JobContext(llm_client=FakeLLMClient(ONE_REPLY))

    _run(pg_conn, "portfolio_cycle", ctx, clock)
    clock.advance(days=2)  # the cadence is due again, but the rollup is unchanged
    _run(pg_conn, "portfolio_cycle", ctx, clock)

    first, second = _runs(pg_conn, "portfolio_cycle")
    assert first["result"]["comms"] == "dispatched" and len(spy.calls) == 1
    assert "comms" not in second["result"]


def test_no_portfolio_draft_is_added_while_an_unreviewed_one_exists(pg_conn, portfolio_comms_org):
    org_id, spy = portfolio_comms_org
    _old_unreviewed_draft(pg_conn, org_id, as_of=T0)  # this job runs against the fixed Clock, not real now()

    _run(pg_conn, "portfolio_cycle", JobContext(llm_client=FakeLLMClient(ONE_REPLY)), Clock())

    assert spy.calls == []
    assert _runs(pg_conn, "portfolio_cycle")[0]["result"]["comms"] == "skipped_unreviewed_draft"


def test_the_scheduled_cycle_cli_still_drafts_portfolio_comms_ungated(pg_conn, portfolio_comms_org):
    org_id, spy = portfolio_comms_org
    _old_unreviewed_draft(pg_conn, org_id)
    run_portfolio_rollup(pg_conn, org_id, llm_client=FakeLLMClient(ONE_REPLY))

    outcome = orchestrator.run_portfolio_comms_cadence(pg_conn, org_id)

    assert outcome["outcome"] == "dispatched" and len(spy.calls) == 1


def test_an_org_that_has_spent_its_allowance_skips_the_portfolio_and_digest_jobs(pg_conn, portfolio_org):
    grant_entitlement(pg_conn, portfolio_org, "digest")
    limit = SINGLE_AGENT_MIN_ALLOWANCE - 1
    agent_config.set_config(pg_conn, "worker", "limits", {"llm_calls_per_24h": limit}, org_id=portfolio_org)
    quiet = FakeLLMClient(NO_CALLS)

    for name in ("portfolio_cycle", "digest_daily"):
        _run(pg_conn, name, JobContext(llm_client=quiet), Clock())
        result = _runs(pg_conn, name)[0]["result"]
        assert result["skipped"] == "llm_cap"
        assert result["limit"] == limit
        if name == "portfolio_cycle":
            assert result["cross_project_findings"] == 0
            assert result["contradictions_found"] == 0
            assert result["contradictions_promoted"] == 0
    assert _calls(quiet) == 0


@pytest.mark.parametrize("name, next_due", [
    # T0 is Sunday 2026-09-20 12:00 UTC.
    ("digest_daily", timedelta(hours=21)),            # Monday 09:00
    ("digest_weekly", timedelta(hours=21)),           # Monday 09:00, after that day's 08:00
    ("digest_monthly", timedelta(days=11, hours=21)),  # October 1st, 09:00
])
def test_digests_run_on_their_own_calendar(pg_conn, digest_org, name, next_due):
    seed_project(pg_conn, digest_org, "Atlas")
    clock = Clock()
    ctx = JobContext(llm_client=FakeLLMClient(NO_CALLS))  # nothing to report, so no LLM call is ever needed

    assert _run(pg_conn, name, ctx, clock)[0].status == "succeeded"  # a scope that has never run is due
    clock.advance(hours=1)
    assert _run(pg_conn, name, ctx, clock)[0].status == "not_due"
    clock.now = T0 + next_due
    assert _run(pg_conn, name, ctx, clock)[0].status == "succeeded"
    clock.advance(hours=1)
    assert _run(pg_conn, name, ctx, clock)[0].status == "not_due"
    assert all(r["result"]["skipped"] == "nothing_changed" for r in _runs(pg_conn, name))


def test_the_full_catalog_runs_cleanly_against_an_org_with_everything_entitled(pg_conn, portfolio_org):
    for agent in ("digest", "status", "risk", "comms", "task_updates"):
        grant_entitlement(pg_conn, portfolio_org, agent)

    outcomes = tick(build_catalog(), JobContext(llm_client=FakeLLMClient(ONE_REPLY * 20), email_sender=FakeEmailSender()), factory(pg_conn), Clock())

    assert [o.status for o in outcomes if o.status not in ("succeeded", "not_due")] == []
