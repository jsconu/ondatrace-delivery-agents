"""A pilot's source choice stops existing reads, not just new connection buttons."""

import pytest

from pmo_agents import pilot_setup
from pmo_agents.config import settings
from pmo_agents.connectors import signal_sync, sync
from pmo_agents.connectors.tools import mark_connector_sync_pending
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.worker import jobs
from pmo_agents.worker.runner import Scope
from tests.fixtures.connector_fixtures import seed_org_connector
from tests.fixtures.portfolio_fixtures import seed_project


@pytest.fixture()
def pilot_reads(monkeypatch, pg_conn, org_id):
    monkeypatch.setattr(settings, "pilot_setup", True)
    monkeypatch.setattr(settings, "pilot_paused_features", [])
    pilot_setup.set_sources(pg_conn, org_id, ["jira"])
    grant_entitlement(pg_conn, org_id, "project_signals")


@pytest.mark.parametrize("kind,key", [
    ("slack_comms", "slack"), ("slack_signal", "slack"),
    ("jira_cloud_ppm", "jira"), ("jira_cloud_site", "jira"),
    ("teams_signal", "teams"), ("salesforce_signal", "salesforce"),
    ("smartsheet_signal", "smartsheet"), ("kantata_signal", "kantata"),
    ("google_email", "google_workspace"), ("google_calendar", "google_workspace"),
    ("microsoft_email", "microsoft_365"), ("microsoft_calendar", "microsoft_365"),
])
def test_stored_source_types_follow_the_org_choice(pilot_reads, pg_conn, org_id, kind, key):
    pilot_setup.set_sources(pg_conn, org_id, [key])
    assert pilot_setup.read_allowed(pg_conn, org_id, kind)
    pilot_setup.set_sources(pg_conn, org_id, ["jira" if key != "jira" else "slack"])
    assert not pilot_setup.read_allowed(pg_conn, org_id, kind)


def test_gmail_pause_applies_even_without_pilot_setup(pilot_reads, monkeypatch, pg_conn, org_id):
    monkeypatch.setattr(settings, "pilot_setup", False)
    monkeypatch.setattr(settings, "pilot_paused_features", ["gmail"])
    assert not pilot_setup.read_allowed(pg_conn, org_id, "google_email")
    assert pilot_setup.read_allowed(pg_conn, org_id, "google_calendar")
    assert pilot_setup.read_allowed(pg_conn, org_id, "microsoft_email")


def test_choices_are_per_org_and_unknown_connectors_fail_closed(pilot_reads, pg_conn, org_id):
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Non-pilot') RETURNING id").fetchone()["id"])
    assert not pilot_setup.read_allowed(pg_conn, org_id, "slack_signal")
    assert not pilot_setup.read_allowed(pg_conn, org_id, "future_signal")
    assert pilot_setup.read_allowed(pg_conn, other, "slack_signal")


@pytest.mark.parametrize("category,kind,run", [
    ("ppm", "jira_cloud_ppm", sync.sync_ppm_tasks),
    ("comms", "slack_comms", sync.sync_comms_messages),
    ("signal", "slack_signal", sync.sync_signal_messages),
])
def test_direct_sync_reads_nothing_and_keeps_its_cursor(pilot_reads, pg_conn, org_id, monkeypatch,
                                                     category, kind, run):
    pilot_setup.set_sources(pg_conn, org_id, ["microsoft_365"])
    project = seed_project(pg_conn, org_id, "Portal") if category != "signal" else None
    connector = seed_org_connector(pg_conn, org_id, project, kind, category)
    pg_conn.execute("UPDATE org_connectors SET last_synced_at = '2026-10-01', signal_sync_checkpoint = 'saved' WHERE id = %s",
                    (connector,))
    monkeypatch.setattr(sync, "get_connector", lambda *a: pytest.fail("Created a provider adapter while paused"))
    result = run(pg_conn, org_id, connector)
    assert not result["synced"] and not result["sync_complete"]
    state = pg_conn.execute("SELECT last_synced_at, signal_sync_checkpoint FROM org_connectors WHERE id = %s",
                            (connector,)).fetchone()
    assert state["last_synced_at"].date().isoformat() == "2026-10-01" and state["signal_sync_checkpoint"] == "saved"


def test_regular_triggered_and_queued_syncs_use_current_choice(pilot_reads, pg_conn, org_id, monkeypatch):
    project = seed_project(pg_conn, org_id, "Portal")
    jira = seed_org_connector(pg_conn, org_id, project, "jira_cloud_ppm", "ppm")
    slack = seed_org_connector(pg_conn, org_id, None, "slack_signal", "signal")
    for connector in (jira, slack):
        mark_connector_sync_pending(pg_conn, connector)
    regular = jobs._connector_sync_scopes(pg_conn)
    assert {s.key for s in regular} == {jira}
    assert {s.key for s in jobs._triggered_connector_sync_scopes(pg_conn)} == {jira}
    # A run enumerated before the change must not create an adapter or clear the pending cursor.
    pilot_setup.set_sources(pg_conn, org_id, ["slack"])
    monkeypatch.setattr(sync, "get_connector", lambda *a: pytest.fail("Queued a provider call after deselection"))
    assert jobs._run_triggered_connector_sync(pg_conn, regular[0], jobs.JobContext())["status"] == "pilot_source_paused"
    assert pg_conn.execute("SELECT 1 FROM pending_connector_syncs WHERE org_connector_id = %s", (jira,)).fetchone()
    pilot_setup.set_sources(pg_conn, org_id, ["jira"])
    assert {s.key for s in jobs._triggered_connector_sync_scopes(pg_conn)} == {jira}


def test_native_continuation_rechecks_before_decrypting_cursor_or_refreshing(pilot_reads, pg_conn, org_id,
                                                                          member_id, monkeypatch):
    connector = seed_org_connector(pg_conn, org_id, None, "teams_signal", "signal",
                                   config={"owner_user_id": member_id})
    pg_conn.execute("UPDATE org_connectors SET signal_sync_checkpoint = 'saved' WHERE id = %s", (connector,))
    monkeypatch.setattr(signal_sync, "get_connector", lambda *a: pytest.fail("Read an unchosen Teams source"))
    result = signal_sync.sync_native_signals(pg_conn, org_id, connector, require_pending=True)
    assert result["status"] == "pilot_source_paused"


@pytest.mark.parametrize("kind", ["email", "calendar"])
def test_personal_pulls_recheck_before_credential_refresh(pilot_reads, pg_conn, org_id, member_id, kind):
    from pmo_agents.email_sync import tools as email
    from pmo_agents.calendar_sync import tools as calendar
    from tests.fixtures.email_sync_fixtures import FakeEmailClient
    from tests.fixtures.calendar_fixtures import FakeCalendarClient

    module = email if kind == "email" else calendar
    fake = FakeEmailClient(should_fail_refresh=True) if kind == "email" else FakeCalendarClient(should_fail_refresh=True)
    connection = module.create_connection(pg_conn, member_id, "google",
        {"access_token": "old", "refresh_token": "saved", "expires_in": -10}, "pm@example.com")
    scope = Scope(connection, org_id, {"provider": "google", "user_id": member_id})
    # Selected initially; the worker's preparation must see the changed choice.
    pilot_setup.set_sources(pg_conn, org_id, ["google_workspace"])
    assert connection in {s.key for s in getattr(jobs, f"_{kind}_pull_scopes")(pg_conn)}
    pilot_setup.set_sources(pg_conn, org_id, ["jira"])
    assert connection not in {s.key for s in getattr(jobs, f"_{kind}_pull_scopes")(pg_conn)}
    ctx = jobs.JobContext(**{f"{kind}_clients": {"google": fake}})
    assert getattr(jobs, f"_prepare_{kind}_pull")(pg_conn, scope, ctx)["status"] == "pilot_source_paused"
    pull = email.pull_emails_as_signal if kind == "email" else calendar.pull_calendar_events_as_signal
    assert pull(pg_conn, org_id, member_id, connection, fake)["status"] == "pilot_source_paused"
    assert fake.refresh_calls == []
    assert module.fetch_connection(pg_conn, member_id, connection)["access_token"] == "old"


def test_pending_email_and_jira_discovery_scopes_pause_without_losing_progress(pilot_reads, pg_conn, org_id, member_id):
    from pmo_agents.email_sync import tools as email
    connection = email.create_connection(pg_conn, member_id, "microsoft",
        {"access_token": "old", "refresh_token": "saved", "expires_in": 3600}, "pm@example.com")
    pg_conn.execute("INSERT INTO email_signal_sync_states (org_id, connection_id, account_generation, checkpoint) "
                    "SELECT %s, id, signal_account_generation, 'saved' FROM user_email_connections WHERE id = %s",
                    (org_id, connection))
    site = seed_org_connector(pg_conn, org_id, None, "jira_cloud_site", "site")
    assert {s.key for s in jobs._jira_site_scopes(pg_conn)} == {site}
    assert jobs._email_continue_scopes(pg_conn) == []
    pilot_setup.set_sources(pg_conn, org_id, ["microsoft_365"])
    assert jobs._jira_site_scopes(pg_conn) == []
    assert len(jobs._email_continue_scopes(pg_conn)) == 1
    assert pg_conn.execute("SELECT checkpoint FROM email_signal_sync_states WHERE connection_id = %s",
                           (connection,)).fetchone()["checkpoint"] == "saved"


def test_jira_import_and_discovery_do_not_open_a_client_after_deselection(pilot_reads, pg_conn, org_id,
                                                                       member_id, monkeypatch):
    from pmo_agents import jira_import
    site = seed_org_connector(pg_conn, org_id, None, "jira_cloud_site", "site")
    old_scope = jobs._jira_site_scopes(pg_conn)[0]
    pilot_setup.set_sources(pg_conn, org_id, ["slack"])
    monkeypatch.setattr(jira_import, "_site_client", lambda *a: pytest.fail("Opened Jira after deselection"))
    assert jobs._run_jira_site_discovery(pg_conn, old_scope, jobs.JobContext())["status"] == "pilot_source_paused"
    for run in (lambda: jira_import.import_choices(pg_conn, org_id, site),
                lambda: jira_import.import_projects(pg_conn, org_id, site, {"P": "create"}, member_id),
                lambda: jira_import.find_new_projects(pg_conn, org_id, site)):
        with pytest.raises(ValueError, match="isn't one of this pilot's chosen sources"):
            run()
