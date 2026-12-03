"""Tests for the worker's real job catalog (pmo_agents/worker/jobs.py): which scopes each job picks
up, and that running them through tick() reaches the same entry points the CLIs and buttons use.
External clients (LLM, calendar, email) are the same fakes the rest of the suite uses."""

import dataclasses
from datetime import date, datetime, timedelta, timezone

import pytest

from pmo_agents.calendar_sync.base import CalendarEvent
from pmo_agents.calendar_sync.tools import create_connection as create_calendar_connection
from pmo_agents.connectors.tools import mark_connector_sync_pending
from pmo_agents.email_sync.base import EmailMessage
from pmo_agents.email_sync.tools import create_connection as create_email_connection
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.maintenance import prune_job_runs
from pmo_agents.worker import jobs as jobs_module
from pmo_agents.worker.jobs import JobContext, build_catalog
from pmo_agents.worker.runner import tick
from tests.fixtures.calendar_fixtures import FakeCalendarClient
from tests.fixtures.connector_fixtures import seed_org_connector
from tests.fixtures.email_sync_fixtures import FakeEmailClient
from pmo_agents import agent_config
from pmo_agents.llm_client import LLMTurnResult
from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result
from tests.fixtures.portfolio_fixtures import seed_project
from tests.fixtures.worker_fixtures import T0, Clock, factory, open_test_transaction  # noqa: F401
from webapp import queries as webapp_queries


@pytest.fixture(autouse=True)
def _continuous_analysis(pg_conn):
    """These tests cover each job on its own schedule, which is continuous analysis mode. Daily mode,
    where the paid jobs wait for an analysis window, is covered in test_analysis_window.py."""
    pg_conn.execute("ALTER TABLE orgs ALTER COLUMN analysis_mode SET DEFAULT 'continuous'")


def _job(name):
    return next(spec for spec in build_catalog() if spec.name == name)


def _scopes(pg_conn, name) -> dict:
    return {scope.key: scope for scope in _job(name).list_scopes(pg_conn)}


def _run_job(pg_conn, name, ctx=None, clock=None):
    """Runs one job through tick(). The context gets the same clock as the tick, so anything that
    reads the time from the context (the LLM cap's 24-hour window) agrees with the schedule."""
    clock = clock or Clock()
    return tick([_job(name)], dataclasses.replace(ctx or JobContext(), clock=clock), factory(pg_conn), clock)


def _job_runs(pg_conn, name):
    return pg_conn.execute(
        "SELECT scope_key, status, error, result FROM job_runs WHERE job_name = %s ORDER BY started_at", (name,)
    ).fetchall()


def _seed_inbox_message(conn, org_id, body="We should build a customer portal."):
    conn.execute("INSERT INTO inbox_messages (org_id, source, body) VALUES (%s, 'email', %s)", (org_id, body))


# --- connector sync --------------------------------------------------------------------------

def test_connector_sync_covers_only_enabled_connectors_of_entitled_orgs(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Atlas")
    grant_entitlement(pg_conn, org_id, "status")
    live = seed_org_connector(pg_conn, org_id, project_id, "fake_ppm", "ppm")
    seed_org_connector(pg_conn, org_id, project_id, "fake_ppm", "ppm", enabled=False)

    unentitled_org = webapp_queries.create_org(pg_conn, "Unentitled Org")
    seed_org_connector(pg_conn, unentitled_org, seed_project(pg_conn, unentitled_org, "Other"), "fake_ppm", "ppm")

    signal = seed_org_connector(pg_conn, org_id, None, "fake_comms", "signal")

    # A signal connector feeds the project-signal inbox, so "entitled to something" is not enough.
    assert set(_scopes(pg_conn, "connector_sync")) == {live}
    grant_entitlement(pg_conn, org_id, "project_signals")
    assert set(_scopes(pg_conn, "connector_sync")) == {live, signal}


def test_connector_sync_runs_a_connector_end_to_end(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Atlas")
    grant_entitlement(pg_conn, org_id, "status")
    connector_id = seed_org_connector(
        pg_conn, org_id, project_id, "fake_ppm", "ppm",
        config={"scripted_tasks": [
            {"external_id": "T-1", "title": "Write the plan", "owner": "sam", "status": "In Progress"},
        ]},
    )

    outcomes = _run_job(pg_conn, "connector_sync")

    assert [(o.scope_key, o.status) for o in outcomes] == [(connector_id, "succeeded")]
    task = pg_conn.execute("SELECT title, owner FROM tasks WHERE project_id = %s", (project_id,)).fetchone()
    assert (task["title"], task["owner"]) == ("Write the plan", "sam")
    assert _job_runs(pg_conn, "connector_sync")[0]["result"]["tasks_created"] == 1


def test_connector_sync_ignores_a_category_it_has_no_sync_function_for(pg_conn, org_id, monkeypatch):
    """A category added to org_connectors later must not be scheduled (and fail every interval)
    until it has a sync function."""
    project_id = seed_project(pg_conn, org_id, "Atlas")
    grant_entitlement(pg_conn, org_id, "status")
    comms = seed_org_connector(pg_conn, org_id, project_id, "fake_comms", "comms")
    assert set(_scopes(pg_conn, "connector_sync")) == {comms}

    monkeypatch.delitem(jobs_module._CONNECTOR_SYNC_BY_CATEGORY, "comms")
    assert _scopes(pg_conn, "connector_sync") == {}


# --- Phase D: event-triggered connector sync -------------------------------------------------

def test_triggered_sync_only_covers_pending_connectors_that_are_also_eligible(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Atlas")
    grant_entitlement(pg_conn, org_id, "status")
    eligible = seed_org_connector(pg_conn, org_id, project_id, "fake_ppm", "ppm")
    disabled = seed_org_connector(pg_conn, org_id, project_id, "fake_ppm", "ppm", enabled=False)
    for connector_id in (eligible, disabled):
        mark_connector_sync_pending(pg_conn, connector_id)

    # Never marked pending at all -- present, eligible, but not in the triggered job's scope.
    seed_org_connector(pg_conn, org_id, project_id, "fake_ppm", "ppm")

    assert set(_scopes(pg_conn, "connector_sync_triggered")) == {eligible}

    pg_conn.execute("UPDATE orgs SET automation_enabled = false WHERE id = %s", (org_id,))
    assert _scopes(pg_conn, "connector_sync_triggered") == {}


def test_triggered_sync_runs_the_connector_and_clears_the_pending_marker(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Atlas")
    grant_entitlement(pg_conn, org_id, "status")
    connector_id = seed_org_connector(
        pg_conn, org_id, project_id, "fake_ppm", "ppm",
        config={"scripted_tasks": [
            {"external_id": "T-1", "title": "Write the plan", "owner": "sam", "status": "In Progress"},
        ]},
    )
    mark_connector_sync_pending(pg_conn, connector_id)

    outcomes = _run_job(pg_conn, "connector_sync_triggered")

    assert [(o.scope_key, o.status) for o in outcomes] == [(connector_id, "succeeded")]
    task = pg_conn.execute("SELECT title FROM tasks WHERE project_id = %s", (project_id,)).fetchone()
    assert task["title"] == "Write the plan"  # the real sync ran, not a no-op
    assert pg_conn.execute(
        "SELECT count(*) AS n FROM pending_connector_syncs WHERE org_connector_id = %s", (connector_id,)
    ).fetchone()["n"] == 0


def test_a_failed_triggered_sync_leaves_the_connector_pending_for_the_next_try(pg_conn, org_id, monkeypatch):
    project_id = seed_project(pg_conn, org_id, "Atlas")
    grant_entitlement(pg_conn, org_id, "status")
    connector_id = seed_org_connector(pg_conn, org_id, project_id, "fake_ppm", "ppm")
    mark_connector_sync_pending(pg_conn, connector_id)

    def _boom(conn, org_id, connector_id):
        raise RuntimeError("vendor is down")

    monkeypatch.setitem(jobs_module._CONNECTOR_SYNC_BY_CATEGORY, "ppm", _boom)

    outcomes = _run_job(pg_conn, "connector_sync_triggered")

    assert [(o.scope_key, o.status) for o in outcomes] == [(connector_id, "failed")]
    assert pg_conn.execute(
        "SELECT count(*) AS n FROM pending_connector_syncs WHERE org_connector_id = %s", (connector_id,)
    ).fetchone()["n"] == 1  # still there -- the next tick retries it


# --- project signal scan ---------------------------------------------------------------------

def test_signal_scan_covers_only_entitled_orgs_that_have_new_messages(pg_conn, org_id):
    _seed_inbox_message(pg_conn, org_id)
    assert _scopes(pg_conn, "signal_scan") == {}  # not entitled

    grant_entitlement(pg_conn, org_id, "project_signals")
    assert set(_scopes(pg_conn, "signal_scan")) == {org_id}

    pg_conn.execute("UPDATE inbox_messages SET status = 'reviewed' WHERE org_id = %s", (org_id,))
    assert _scopes(pg_conn, "signal_scan") == {}  # nothing left to scan


def test_signal_scan_runs_the_agent_and_stops_scheduling_once_the_inbox_is_empty(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "project_signals")
    _seed_inbox_message(pg_conn, org_id)
    llm = FakeLLMClient([
        tool_call_result([("c1", "flag_project_signal", {
            "suggested_name": "Customer Portal", "rationale": "The message asks for a customer portal.",
        })]),
    ])
    clock = Clock()

    outcomes = _run_job(pg_conn, "signal_scan", JobContext(llm_client=llm), clock)

    assert [o.status for o in outcomes] == ["succeeded"]
    assert _job_runs(pg_conn, "signal_scan")[0]["result"]["suggestions_created"] == 1
    suggestion = pg_conn.execute("SELECT suggested_name FROM project_suggestions WHERE org_id = %s", (org_id,)).fetchone()
    assert suggestion["suggested_name"] == "Customer Portal"

    clock.advance(hours=1)
    assert _run_job(pg_conn, "signal_scan", JobContext(llm_client=llm), clock) == []  # no scope, no run


# --- calendar and email pulls ----------------------------------------------------------------

PULL_KINDS = {
    "calendar_pull": dict(
        table="user_calendar_connections", create=create_calendar_connection, fake=FakeCalendarClient,
        clients="calendar_clients", source="google_calendar",
        item=CalendarEvent("evt-1", "Kickoff for the Atlas rollout", date(2026, 10, 1)),
        scripted="scripted_events", list_method="list_upcoming_events",
    ),
    "email_pull": dict(
        table="user_email_connections", create=create_email_connection, fake=FakeEmailClient,
        clients="email_clients", source="google_email",
        item=EmailMessage("m-1", "Atlas rollout", "pat@example.com", "Can we get started?", T0),
        scripted="scripted_messages", list_method="list_recent_messages",
    ),
}
_pull = pytest.mark.parametrize("job", PULL_KINDS)


def _connected_user(pg_conn, kind, email, org_ids, expires_in=3600):
    user = webapp_queries.create_user(pg_conn, email, "unused", org_ids)
    connection_id = kind["create"](
        pg_conn, user["user_id"], "google",
        {"access_token": "a", "refresh_token": "r", "expires_in": expires_in}, email,
    )
    return connection_id


@_pull
def test_pulls_cover_only_single_org_users_in_entitled_orgs(pg_conn, org_id, job):
    kind = PULL_KINDS[job]
    second_org = webapp_queries.create_org(pg_conn, "Second Org")
    unentitled_org = webapp_queries.create_org(pg_conn, "Unentitled Org")
    grant_entitlement(pg_conn, org_id, "project_signals")
    grant_entitlement(pg_conn, second_org, "project_signals")

    single = _connected_user(pg_conn, kind, "single@example.com", [org_id])
    _connected_user(pg_conn, kind, "multi@example.com", [org_id, second_org])  # ambiguous org: skipped
    _connected_user(pg_conn, kind, "unentitled@example.com", [unentitled_org])

    assert set(_scopes(pg_conn, job)) == {single}


@_pull
def test_pulls_file_messages_into_the_users_org_inbox(pg_conn, org_id, job):
    kind = PULL_KINDS[job]
    grant_entitlement(pg_conn, org_id, "project_signals")
    connection_id = _connected_user(pg_conn, kind, "pat@example.com", [org_id])
    client = kind["fake"]()
    setattr(client, kind["scripted"], [kind["item"]])

    outcomes = _run_job(pg_conn, job, JobContext(**{kind["clients"]: {"google": client}}))

    assert [(o.scope_key, o.status) for o in outcomes] == [(connection_id, "succeeded")]
    rows = pg_conn.execute("SELECT source, status FROM inbox_messages WHERE org_id = %s", (org_id,)).fetchall()
    assert [(r["source"], r["status"]) for r in rows] == [(kind["source"], "new")]


@_pull
def test_a_revoked_connection_is_recorded_as_reauth_required_not_reported(pg_conn, org_id, job, monkeypatch):
    """The user revoking access is an expected condition, not a system fault: it must not reach
    Sentry every 30 minutes, but it must still be visible on the run."""
    reported = []
    monkeypatch.setattr("sentry_sdk.capture_exception", lambda exc: reported.append(exc))
    kind = PULL_KINDS[job]
    grant_entitlement(pg_conn, org_id, "project_signals")
    _connected_user(pg_conn, kind, "pat@example.com", [org_id], expires_in=-3600)  # already expired
    client = kind["fake"](should_fail_refresh=True)

    outcomes = _run_job(pg_conn, job, JobContext(**{kind["clients"]: {"google": client}}))

    assert [o.status for o in outcomes] == ["succeeded"]
    assert _job_runs(pg_conn, job)[0]["result"]["status"] == "reauth_required"
    assert reported == []


def _provider_is_down(*args, **kwargs):
    raise RuntimeError("provider is down")


@_pull
def test_a_refreshed_token_is_kept_even_when_the_pull_then_fails(pg_conn, org_id, job):
    """A provider can rotate the refresh token the moment it is redeemed. If the pull that follows
    fails and rolled the new token back, the stored one would be stale though the provider has
    already replaced it -- a permanent, silent 'reconnect required'. The refresh runs in the job's
    prepare step precisely so it is saved regardless."""
    kind = PULL_KINDS[job]
    grant_entitlement(pg_conn, org_id, "project_signals")
    connection_id = _connected_user(pg_conn, kind, "pat@example.com", [org_id], expires_in=-3600)
    client = kind["fake"]()
    setattr(client, kind["list_method"], _provider_is_down)

    outcomes = _run_job(pg_conn, job, JobContext(**{kind["clients"]: {"google": client}}))

    assert [o.status for o in outcomes] == ["failed"]
    row = pg_conn.execute(f"SELECT token_expires_at FROM {kind['table']} WHERE id = %s", (connection_id,)).fetchone()
    assert row["token_expires_at"] > datetime.now(timezone.utc)  # it had expired: the refresh persisted
    assert len(client.refresh_calls) == 1  # and the pull did not redundantly refresh again


# --- maintenance -----------------------------------------------------------------------------

def test_prune_job_runs_deletes_only_history_past_the_retention_window(pg_conn):
    now = datetime.now(timezone.utc)
    for age_days, scope in ((40, "old"), (1, "recent")):
        pg_conn.execute(
            "INSERT INTO job_runs (job_name, scope_key, status, started_at, finished_at) "
            "VALUES ('any_job', %s, 'succeeded', %s, %s)",
            (scope, now - timedelta(days=age_days), now - timedelta(days=age_days)),
        )

    assert prune_job_runs(pg_conn) == 1
    assert [r["scope_key"] for r in _job_runs(pg_conn, "any_job")] == ["recent"]


def test_the_full_catalog_runs_cleanly_against_an_empty_database(pg_conn):
    outcomes = tick(build_catalog(), JobContext(), factory(pg_conn), Clock())

    assert {o.job for o in outcomes} == {
        "cleanup_rate_limit_attempts", "enforce_legacy_billing_grace_period", "prune_job_runs", "site_health",
        "expire_mcp_sign_ins", "support_escalations", "end_design_partner_terms",
    }
    assert {o.status for o in outcomes} == {"succeeded"}


# --- automation switch and timezone ------------------------------------------------------------

def test_org_scoped_jobs_skip_orgs_with_automation_off(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "project_signals")
    connector = seed_org_connector(pg_conn, org_id, seed_project(pg_conn, org_id, "Atlas"), "fake_ppm", "ppm")
    calendar = _connected_user(pg_conn, PULL_KINDS["calendar_pull"], "u@example.com", [org_id])
    _seed_inbox_message(pg_conn, org_id)

    def all_scopes():
        return {name: set(_scopes(pg_conn, name)) for name in ("connector_sync", "calendar_pull", "signal_scan")}

    assert all_scopes() == {"connector_sync": {connector}, "calendar_pull": {calendar}, "signal_scan": {org_id}}

    pg_conn.execute("UPDATE orgs SET automation_enabled = false WHERE id = %s", (org_id,))
    assert all_scopes() == {"connector_sync": set(), "calendar_pull": set(), "signal_scan": set()}


def test_scopes_carry_their_orgs_timezone(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "project_signals")
    _seed_inbox_message(pg_conn, org_id)
    pg_conn.execute("UPDATE orgs SET timezone = 'America/Denver' WHERE id = %s", (org_id,))

    assert _scopes(pg_conn, "signal_scan")[org_id].timezone == "America/Denver"


# --- signal scan: spending, the cap, and failing messages --------------------------------------

def _new_message_count(pg_conn, org_id):
    return pg_conn.execute(
        "SELECT count(*) AS c FROM inbox_messages WHERE org_id = %s AND status = 'new'", (org_id,)
    ).fetchone()["c"]


def test_signal_scan_records_what_it_spent(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "project_signals")
    _seed_inbox_message(pg_conn, org_id, "one")
    _seed_inbox_message(pg_conn, org_id, "two")
    llm = FakeLLMClient([text_result("not a project"), text_result("not a project")])

    _run_job(pg_conn, "signal_scan", JobContext(llm_client=llm))

    assert _job_runs(pg_conn, "signal_scan")[0]["result"]["llm"]["calls"] == 2


def test_signal_scan_never_spends_past_the_orgs_cap(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "project_signals")
    agent_config.set_config(pg_conn, "worker", "limits", {"llm_calls_per_24h": 2}, org_id=org_id)
    for body in ("one", "two", "three"):
        _seed_inbox_message(pg_conn, org_id, body)
    ctx = JobContext(llm_client=FakeLLMClient([text_result("not a project")] * 3))
    clock = Clock()

    _run_job(pg_conn, "signal_scan", ctx, clock)  # the cap of 2 bounds the batch
    first = _job_runs(pg_conn, "signal_scan")[0]["result"]
    assert (first["messages_scanned"], first["llm"]["calls"]) == (2, 2)
    assert _new_message_count(pg_conn, org_id) == 1

    clock.advance(minutes=31)  # due again, but the allowance is spent: recorded as skipped, no call made
    _run_job(pg_conn, "signal_scan", ctx, clock)
    skipped = _job_runs(pg_conn, "signal_scan")[1]["result"]
    assert (skipped["skipped"], skipped["limit"], skipped["llm"]["calls"]) == ("llm_cap", 2, 0)
    assert _new_message_count(pg_conn, org_id) == 1

    clock.advance(hours=24)  # the window has rolled past the earlier calls
    _run_job(pg_conn, "signal_scan", ctx, clock)
    assert _new_message_count(pg_conn, org_id) == 0


class _FailsOnPoison:
    def send(self, system, messages, tools):
        if "poison" in messages[0]["content"]:
            raise RuntimeError("cannot classify this")
        return text_result("not a project")


def test_a_scan_with_a_failing_message_is_still_recorded(pg_conn, org_id):
    """The scan reports failures keyed by message id, which are UUIDs; storing that result used to
    be impossible, which would have lost the whole run."""
    grant_entitlement(pg_conn, org_id, "project_signals")
    _seed_inbox_message(pg_conn, org_id, "fine")
    _seed_inbox_message(pg_conn, org_id, "poison")

    outcomes = _run_job(pg_conn, "signal_scan", JobContext(llm_client=_FailsOnPoison()))

    assert [o.status for o in outcomes] == ["failed"]
    row = _job_runs(pg_conn, "signal_scan")[0]
    assert row["status"] == "failed" and row["error"]
    result = row["result"]
    assert result["messages_scanned"] == 1
    assert len(result["errors"]) == 1


def test_a_message_that_used_up_its_scan_attempts_is_not_scheduled(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "project_signals")
    _seed_inbox_message(pg_conn, org_id, "poison")
    assert set(_scopes(pg_conn, "signal_scan")) == {org_id}

    pg_conn.execute("UPDATE inbox_messages SET scan_attempts = 3 WHERE org_id = %s", (org_id,))

    assert _scopes(pg_conn, "signal_scan") == {}


# --- reconnect notices -------------------------------------------------------------------------

def _reauth_notices(pg_conn, org_id):
    return pg_conn.execute(
        "SELECT title, status, connection_id FROM notifications WHERE org_id = %s AND kind = 'connection_reauth'",
        (org_id,),
    ).fetchall()


@_pull
def test_a_revoked_connection_creates_one_reconnect_notice_that_clears_on_recovery(pg_conn, org_id, job):
    kind = PULL_KINDS[job]
    what = job.split("_")[0]  # "calendar" or "email"
    grant_entitlement(pg_conn, org_id, "project_signals")
    connection_id = _connected_user(pg_conn, kind, "pat@example.com", [org_id], expires_in=-3600)
    broken = JobContext(**{kind["clients"]: {"google": kind["fake"](should_fail_refresh=True)}})
    clock = Clock()

    _run_job(pg_conn, job, broken, clock)
    clock.advance(minutes=31)
    _run_job(pg_conn, job, broken, clock)  # still broken on the next run: still ONE notice

    (notice,) = _reauth_notices(pg_conn, org_id)
    assert (notice["status"], str(notice["connection_id"])) == ("unread", connection_id)
    assert what in notice["title"].lower()

    clock.advance(minutes=31)
    _run_job(pg_conn, job, JobContext(**{kind["clients"]: {"google": kind["fake"]()}}), clock)  # reconnected

    assert [n["status"] for n in _reauth_notices(pg_conn, org_id)] == ["dismissed"]


def test_meeting_process_only_picks_orgs_that_turned_it_on(pg_conn, entitled_org_id):
    from pmo_agents.meeting_agent import tools as meeting_tools
    from pmo_agents.worker import jobs as worker_jobs
    from pmo_agents.entitlements import grant_entitlement
    grant_entitlement(pg_conn, entitled_org_id, "project_signals")
    pg_conn.execute("UPDATE orgs SET automation_enabled = true WHERE id = %s", (entitled_org_id,))
    meeting_tools.set_meeting_analysis_enabled(pg_conn, entitled_org_id, True)
    assert worker_jobs._meeting_process_scopes(pg_conn) == []          # nothing waiting yet
    meeting_tools.stage_meeting(pg_conn, entitled_org_id, "upload", "Steering", "Leo: slip")
    assert [s.org_id for s in worker_jobs._meeting_process_scopes(pg_conn)] == [entitled_org_id]
    pg_conn.execute("UPDATE orgs SET meeting_analysis_enabled = false WHERE id = %s", (entitled_org_id,))
    assert worker_jobs._meeting_process_scopes(pg_conn) == []



def test_meeting_transcript_sync_scope_requires_every_consent_gate(pg_conn, org_id):
    from pmo_agents.calendar_sync.tools import create_connection, enable_transcript_sync
    from pmo_agents.entitlements import grant_entitlement

    user = webapp_queries.create_user(pg_conn, "teams-sync@example.com", "unused", [org_id])
    connection_id = create_connection(
        pg_conn, user["user_id"], "microsoft",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600},
        "teams-sync@example.com", transcripts_enabled=True,
    )
    enable_transcript_sync(pg_conn, org_id, user["user_id"], connection_id)
    grant_entitlement(pg_conn, org_id, "project_signals")

    # Org automation is on in the normal org fixture, but meeting analysis is an independent Owner gate.
    assert jobs_module._meeting_transcript_sync_scopes(pg_conn) == []
    pg_conn.execute("UPDATE orgs SET meeting_analysis_enabled = true WHERE id = %s", (org_id,))
    scopes = jobs_module._meeting_transcript_sync_scopes(pg_conn)
    assert len(scopes) == 1
    assert scopes[0].key == f"{org_id}:{connection_id}"
    assert scopes[0].payload["connection_id"] == connection_id

    pg_conn.execute(
        "UPDATE meeting_transcript_sync_states SET enabled = false WHERE org_id = %s AND connection_id = %s",
        (org_id, connection_id),
    )
    assert jobs_module._meeting_transcript_sync_scopes(pg_conn) == []


def test_pending_transcript_scan_gets_fast_continuation_without_starting_fresh_work(pg_conn, org_id):
    from pmo_agents.calendar_sync.base import MeetingTranscript, TranscriptBatch
    from pmo_agents.calendar_sync.tools import create_connection, enable_transcript_sync
    from pmo_agents.entitlements import grant_entitlement

    class PagedCalendar(FakeCalendarClient):
        def __init__(self):
            super().__init__()
            self.batch_calls = []

        def list_recent_transcripts_batch(self, access_token, since, checkpoint=None, *, now=None, max_pages=3):
            self.batch_calls.append((checkpoint, now))
            artifact = MeetingTranscript(
                external_id='m:first' if checkpoint is None else 'm:second',
                title='Program steering',
                occurred_at=datetime(2026, 10, 1, 14, tzinfo=timezone.utc),
                text='Morgan: The release is blocked.',
                attendees=[],
            )
            if checkpoint is None:
                return TranscriptBatch(
                    [artifact],
                    {'kind': 'calendar_view',
                     'url': 'https://graph.microsoft.com/v1.0/me/calendarView?$skip=150',
                     'seen': ['one', 'two', 'three']},
                )
            return TranscriptBatch([artifact])

    user = webapp_queries.create_user(pg_conn, "teams-paged@example.com", "unused", [org_id])
    connection_id = create_connection(
        pg_conn, user["user_id"], "microsoft",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600},
        "teams-paged@example.com", transcripts_enabled=True,
    )
    enable_transcript_sync(pg_conn, org_id, user["user_id"], connection_id)
    grant_entitlement(pg_conn, org_id, "project_signals")
    pg_conn.execute("UPDATE orgs SET meeting_analysis_enabled = true WHERE id = %s", (org_id,))
    client = PagedCalendar()
    ctx = JobContext(calendar_clients={"microsoft": client})
    clock = Clock()

    first = _run_job(pg_conn, "meeting_transcript_sync", ctx, clock)
    assert [outcome.status for outcome in first] == ["succeeded"]
    assert _job_runs(pg_conn, "meeting_transcript_sync")[0]["result"]["sync_complete"] is False
    pending = jobs_module._meeting_transcript_continue_scopes(pg_conn)
    assert [scope.key for scope in pending] == [f"{org_id}:{connection_id}"]

    continued = _run_job(pg_conn, "meeting_transcript_continue", ctx, clock)
    assert [outcome.status for outcome in continued] == ["succeeded"]
    assert _job_runs(pg_conn, "meeting_transcript_continue")[0]["result"]["sync_complete"] is True
    assert jobs_module._meeting_transcript_continue_scopes(pg_conn) == []
    assert client.batch_calls[0][1] == client.batch_calls[1][1]
    assert pg_conn.execute(
        "SELECT count(*) AS n FROM meeting_records WHERE org_id = %s", (org_id,)
    ).fetchone()["n"] == 2

    calls = len(client.batch_calls)
    clock.advance(minutes=1)
    assert _run_job(pg_conn, "meeting_transcript_continue", ctx, clock) == []
    assert len(client.batch_calls) == calls


def test_meeting_transcript_sync_job_stages_before_meeting_process(pg_conn, org_id):
    from pmo_agents.calendar_sync.base import MeetingTranscript
    from pmo_agents.calendar_sync.tools import create_connection, enable_transcript_sync
    from pmo_agents.entitlements import grant_entitlement

    user = webapp_queries.create_user(pg_conn, "teams-run@example.com", "unused", [org_id])
    connection_id = create_connection(
        pg_conn, user["user_id"], "microsoft",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600},
        "teams-run@example.com", transcripts_enabled=True,
    )
    enable_transcript_sync(pg_conn, org_id, user["user_id"], connection_id)
    grant_entitlement(pg_conn, org_id, "project_signals")
    pg_conn.execute("UPDATE orgs SET meeting_analysis_enabled = true WHERE id = %s", (org_id,))
    client = FakeCalendarClient()
    client.scripted_transcripts = [
        MeetingTranscript(
            external_id="m:t", title="Program steering",
            occurred_at=datetime(2026, 10, 1, 14, tzinfo=timezone.utc),
            text="Morgan: The release is blocked.", attendees=[],
        )
    ]

    outcomes = _run_job(
        pg_conn, "meeting_transcript_sync",
        JobContext(calendar_clients={"microsoft": client}),
    )
    assert [(o.scope_key, o.status) for o in outcomes] == [(f"{org_id}:{connection_id}", "succeeded")]
    row = pg_conn.execute(
        "SELECT source, status, transcript_text FROM meeting_records WHERE org_id = %s", (org_id,)
    ).fetchone()
    assert row["source"] == "teams"
    assert row["status"] == "queued"
    assert "release is blocked" in row["transcript_text"]


def test_jira_site_discovery_checks_each_connected_site_of_automated_orgs(pg_conn, org_id, monkeypatch):
    from pmo_agents import jira_import
    from tests.fixtures.jira_fixtures import CREDS, SITE, FakeJiraSite, jira_project, use_fake_jira

    owner = pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('j@x.example', 'x') RETURNING id").fetchone()["id"]
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id, is_owner) VALUES (%s, %s, true)", (owner, org_id))
    use_fake_jira(monkeypatch, FakeJiraSite([jira_project("MOB", "Mobile app", updated="2026-09-19T09:00:00.000+0000")]))
    site_id = jira_import.connect_site(pg_conn, org_id, str(owner), SITE, CREDS["email"], CREDS["api_token"])

    assert set(_scopes(pg_conn, "jira_site_discovery")) == {site_id}
    _run_job(pg_conn, "jira_site_discovery")

    [run] = _job_runs(pg_conn, "jira_site_discovery")
    assert run["status"] == "succeeded" and run["result"] == {"new_projects": ["MOB"]}


def test_today_scan_runs_every_30_minutes_for_orgs_with_something_to_scan(pg_conn, org_id):
    assert _scopes(pg_conn, "today_scan") == {}                      # nothing to scan yet
    seed_project(pg_conn, org_id, "Atlas")
    assert set(_scopes(pg_conn, "today_scan")) == {org_id}

    clock = Clock()
    _run_job(pg_conn, "today_scan", clock=clock)
    clock.advance(minutes=29)
    _run_job(pg_conn, "today_scan", clock=clock)
    clock.advance(minutes=2)
    _run_job(pg_conn, "today_scan", clock=clock)

    assert [r["status"] for r in _job_runs(pg_conn, "today_scan")] == ["succeeded", "succeeded"]


def test_industry_watch_waits_when_the_daily_ai_limit_is_spent(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "industry_watch")
    from pmo_agents.industry_watch import tools as industry_tools

    industry_tools.save_profile(pg_conn, org_id, True, {"industry": "Healthcare"})
    agent_config.set_config(pg_conn, "worker", "limits", {"llm_calls_per_24h": 0}, org_id=org_id)

    _run_job(pg_conn, "industry_watch", ctx=JobContext(llm_client=FakeLLMClient([])))

    [run] = _job_runs(pg_conn, "industry_watch")
    assert run["status"] == "succeeded" and run["result"]["skipped"] == "llm_cap"


# --- portfolio reasoning (always on) --------------------------------------------------------------

def _reasoning_org(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "project_signals")
    seed_project(pg_conn, org_id, "Vega", status="finalized")
    pg_conn.execute("INSERT INTO inbox_messages (org_id, source, body) VALUES (%s, 'email', 'Orion slipped to Oct 20.')", (org_id,))


def _report(*insights):
    return tool_call_result([("r1", "report_insights", {"insights": list(insights)})])


def test_portfolio_reasoning_runs_for_every_org_with_something_to_reason_about(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "project_signals")
    assert _scopes(pg_conn, "portfolio_reasoning") == {}                 # nothing to reason about yet
    pg_conn.execute("INSERT INTO inbox_messages (org_id, source, body) VALUES (%s, 'email', 'Kickoff Monday.')", (org_id,))
    assert set(_scopes(pg_conn, "portfolio_reasoning")) == {org_id}
    pg_conn.execute("UPDATE orgs SET automation_enabled = false WHERE id = %s", (org_id,))
    assert _scopes(pg_conn, "portfolio_reasoning") == {}


def test_portfolio_reasoning_every_30_minutes_costs_nothing_when_nothing_changed(pg_conn, org_id):
    _reasoning_org(pg_conn, org_id)
    insight = {"key": "slip", "headline": "Orion slip", "why": "w", "action": "a", "severity": "high", "evidence": ["E1"],
               "threatens": {"kind": "date", "what": "the Orion delivery"}}
    llm = FakeLLMClient([_report(insight)])
    clock = Clock()
    _run_job(pg_conn, "portfolio_reasoning", ctx=JobContext(llm_client=llm), clock=clock)
    clock.advance(minutes=31)
    _run_job(pg_conn, "portfolio_reasoning", ctx=JobContext(llm_client=llm), clock=clock)

    first, second = _job_runs(pg_conn, "portfolio_reasoning")
    assert first["status"] == "succeeded" and first["result"]["passes"]["org"]["open"] == 1
    assert first["result"]["llm"]["calls"] == 1
    assert second["result"]["passes"]["org"] == {"skipped": "unchanged"} and second["result"]["llm"]["calls"] == 0


def test_portfolio_reasoning_waits_when_the_daily_ai_limit_is_spent(pg_conn, org_id):
    _reasoning_org(pg_conn, org_id)
    agent_config.set_config(pg_conn, "worker", "limits", {"llm_calls_per_24h": 0}, org_id=org_id)
    _run_job(pg_conn, "portfolio_reasoning", ctx=JobContext(llm_client=FakeLLMClient([])))
    [run] = _job_runs(pg_conn, "portfolio_reasoning")
    assert run["status"] == "succeeded" and run["result"]["skipped"] == "llm_cap"


def test_a_failed_pass_fails_the_run_without_undoing_the_others(pg_conn, org_id):
    _reasoning_org(pg_conn, org_id)
    owner = pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('pr@x.example', 'x') RETURNING id").fetchone()["id"]
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (owner, org_id))
    pg_conn.execute("INSERT INTO inbox_messages (org_id, source, body, is_personal, owner_user_id) "
                    "VALUES (%s, 'email', 'My own note', true, %s)", (org_id, owner))
    insight = {"key": "slip", "headline": "Orion slip", "why": "w", "action": "a", "severity": "high", "evidence": ["E1"],
               "threatens": {"kind": "date", "what": "the Orion delivery"}}
    llm = FakeLLMClient([_report(insight), text_result("no tool"), text_result("still no tool")])

    _run_job(pg_conn, "portfolio_reasoning", ctx=JobContext(llm_client=llm))

    [run] = _job_runs(pg_conn, "portfolio_reasoning")
    assert run["status"] == "failed" and run["result"]["passes"]["org"]["open"] == 1
    assert list(run["result"]["errors"]) == [str(owner)] and "no valid report_insights" in run["result"]["errors"][str(owner)]
    assert pg_conn.execute("SELECT count(*) AS n FROM portfolio_findings WHERE finding_type = 'portfolio_insight'").fetchone()["n"] == 1



def test_signal_scan_reuses_exact_classification_after_daily_ai_cap_is_spent(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "project_signals")
    body = "Routine portfolio sync is at 10am."
    _seed_inbox_message(pg_conn, org_id, body)
    clock = Clock()
    first = _run_job(
        pg_conn, "signal_scan", JobContext(llm_client=FakeLLMClient([text_result("routine")])), clock,
    )
    assert first[0].status == "succeeded"

    _seed_inbox_message(pg_conn, org_id, body)
    agent_config.set_config(
        pg_conn, "worker", "limits", {"llm_calls_per_24h": 0}, org_id=org_id,
    )
    clock.advance(minutes=31)
    second = _run_job(pg_conn, "signal_scan", JobContext(llm_client=FakeLLMClient([])), clock)

    assert second[0].status == "succeeded"
    result = _job_runs(pg_conn, "signal_scan")[-1]["result"]
    assert result["classifications_reused"] == 1
    assert result["ai_classifications"] == 0
    assert result["llm"]["calls"] == 0
    assert "skipped" not in result


def test_signal_scan_still_reports_ai_cap_when_only_fresh_messages_remain(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "project_signals")
    _seed_inbox_message(pg_conn, org_id, "Completely new signal.")
    agent_config.set_config(
        pg_conn, "worker", "limits", {"llm_calls_per_24h": 0}, org_id=org_id,
    )

    outcomes = _run_job(pg_conn, "signal_scan", JobContext(llm_client=FakeLLMClient([])))

    assert outcomes[0].status == "succeeded"
    result = _job_runs(pg_conn, "signal_scan")[-1]["result"]
    assert result["skipped"] == "llm_cap"
    assert result["llm"]["calls"] == 0
    assert pg_conn.execute(
        "SELECT count(*) AS n FROM inbox_messages WHERE org_id=%s AND status='new'", (org_id,)
    ).fetchone()["n"] == 1


def test_support_escalation_runs_without_org_automation_and_reports_missing_contact(pg_conn,org_id,member_id,monkeypatch):
    from uuid import uuid4
    from pmo_agents import support_cases
    from pmo_agents.config import settings

    class NoMail:
        configured=False
        def send(self,*args):
            raise AssertionError("An unconfigured sender must not be called")

    monkeypatch.setattr(settings,"support_primary_email","")
    monkeypatch.setattr(settings,"support_backup_email","")
    pg_conn.execute("UPDATE orgs SET automation_enabled=false WHERE id=%s",(org_id,))
    clock=Clock()
    support_cases.create_case(pg_conn,org_id,member_id,"Need help","Safe description",str(uuid4()),now=clock())
    outcomes=_run_job(pg_conn,"support_escalations",JobContext(email_sender=NoMail()),clock)
    assert len(outcomes)==1
    assert outcomes[0].status=="failed"
    row=pg_conn.execute("SELECT last_error,sent_at FROM support_case_alerts").fetchone()
    assert row["last_error"]=="missing_configuration"
    assert row["sent_at"] is None
