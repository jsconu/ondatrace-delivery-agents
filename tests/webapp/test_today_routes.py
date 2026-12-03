from pmo_agents.risk_agent.tools import upsert_risk_from_candidate
from pmo_agents.workspace_discovery import refresh_workspace_discovery
from tests.fixtures.portfolio_fixtures import seed_portfolio_report_row, seed_project
from webapp.auth import get_current_user
from webapp.main import app


def test_today_page_empty_state_when_no_report(client, org_id):
    resp = client.get(f"/orgs/{org_id}/today")
    assert resp.status_code == 200
    assert "Nothing needs attention yet" in resp.text


def test_today_page_starts_with_sources_not_project_setup(client, org_id):
    resp = client.get(f"/orgs/{org_id}/today")
    assert resp.status_code == 200
    assert "Get set up" in resp.text


def test_today_page_keeps_setup_secondary_to_attention(client, org_id):
    resp = client.get(f"/orgs/{org_id}/today")
    assert resp.status_code == 200
    assert "Needs attention" not in resp.text or "Nothing needs attention yet" in resp.text
    # Setup is a one-line summary on Today; the controls live on the Sources page.
    assert f'href="/orgs/{org_id}/sources"' in resp.text


def test_today_page_draft_project_still_counts_as_new_org(client, pg_conn, org_id):
    """A project stuck in 'draft' (an Intake conversation never finished) does NOT make an org
    experienced -- the prompt still shows."""
    seed_project(pg_conn, org_id, "Unfinished Intake", status="draft")
    resp = client.get(f"/orgs/{org_id}/today")
    assert resp.status_code == 200
    assert "Get set up" in resp.text


def test_today_setup_nudges_name_the_real_gaps_once_projects_exist(client, pg_conn, org_id):
    """Get set up stays while there is something to set up, and says what: here, nobody runs the
    project yet. The old generic onboarding card is gone."""
    seed_project(pg_conn, org_id, "Finalized Project", status="finalized")
    resp = client.get(f"/orgs/{org_id}/today")
    assert resp.status_code == 200
    assert "Nobody is set as running Finalized Project" in resp.text
    assert "Start with the work you already have" not in resp.text


def test_today_page_renders_the_top_project_with_a_real_suggested_action(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Website Redesign")
    upsert_risk_from_candidate(
        pg_conn, project_id, "vendor_delay",
        {
            "risk_description": "Vendor asset delivery is overdue", "category": "schedule",
            "severity": "high", "evidence": [],
        },
        "Escalate to the vendor account manager.",
    )
    attention_needed = [
        {"project_id": project_id, "project_name": "Website Redesign", "score": 30, "reasons": ["off_track (weight 30)"]}
    ]
    seed_portfolio_report_row(pg_conn, org_id, attention_needed=attention_needed)

    resp = client.get(f"/orgs/{org_id}/today")
    assert resp.status_code == 200
    assert "Website Redesign" in resp.text
    assert "off_track (weight 30)" in resp.text
    assert "Escalate to the vendor account manager." in resp.text


def test_today_page_org_without_access_returns_403(client):
    resp = client.get("/orgs/00000000-0000-0000-0000-000000000000/today")
    assert resp.status_code == 403


def test_today_page_shows_discovered_work_for_experienced_org(client, pg_conn, org_id):
    seed_project(pg_conn, org_id, "Finalized Project", status="finalized")
    msg_row = pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, body) VALUES (%s, 'chat', 'We need a new intranet.') RETURNING id",
        (org_id,),
    ).fetchone()
    pg_conn.execute(
        "INSERT INTO project_suggestions (org_id, inbox_message_id, suggested_name, rationale, status) "
        "VALUES (%s, %s, 'New Intranet', 'The message describes substantial intranet work.', 'open')",
        (org_id, msg_row["id"]),
    )
    refresh_workspace_discovery(pg_conn, org_id)

    resp = client.get(f"/orgs/{org_id}/today")
    assert resp.status_code == 200
    assert "Ondatrace found work to organize" in resp.text
    assert "New Intranet" in resp.text
    assert "The message describes substantial intranet work." in resp.text


def test_today_page_discovery_works_before_any_project_exists(client, pg_conn, org_id):
    msg_row = pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, body) VALUES (%s, 'chat', 'Partner portal rollout needs coordination.') RETURNING id",
        (org_id,),
    ).fetchone()
    pg_conn.execute(
        "INSERT INTO project_suggestions (org_id, inbox_message_id, suggested_name, rationale, status) "
        "VALUES (%s, %s, 'Partner Portal', 'Multiple teams appear to be coordinating a rollout.', 'open')",
        (org_id, msg_row["id"]),
    )
    refresh_workspace_discovery(pg_conn, org_id)

    resp = client.get(f"/orgs/{org_id}/today")
    assert resp.status_code == 200
    assert "Partner Portal" in resp.text
    assert "Build draft from evidence" in resp.text


def test_today_page_keeps_source_first_onboarding_for_project_manager(client, org_id, test_user):
    app.dependency_overrides[get_current_user] = lambda: {**test_user, "role_category": "project_manager"}
    resp = client.get(f"/orgs/{org_id}/today")
    assert resp.status_code == 200
    assert "Connect a tool" in resp.text


def test_today_page_uses_default_copy_when_no_role_set(client, org_id):
    resp = client.get(f"/orgs/{org_id}/today")
    assert resp.status_code == 200
    assert "Get set up" in resp.text


def test_sources_page_calendar_section_empty_state(client, org_id):
    """Each provider's account card covers calendar too; no separate calendar card."""
    resp = client.get(f"/orgs/{org_id}/sources")
    assert resp.status_code == 200
    assert 'aria-label="Google Workspace source"' in resp.text
    assert 'aria-label="Microsoft 365 source"' in resp.text
    assert "<b>Calendar</b>" not in resp.text and "Finish connecting" not in resp.text


def test_sources_page_calendar_section_shows_sync_button_when_connected(client, pg_conn, org_id, test_user):
    from pmo_agents.calendar_sync.tools import create_connection

    create_connection(
        pg_conn, test_user["id"], "google",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600}, "user@gmail.com",
    )
    resp = client.get(f"/orgs/{org_id}/sources")
    assert resp.status_code == 200
    assert "Sync meetings" in resp.text
    assert "user@gmail.com" in resp.text


def test_sync_calendar_signal_route_pulls_events_into_inbox_messages(
    client, pg_conn, org_id, test_user, fake_calendar_client,
):
    from datetime import date

    from pmo_agents.calendar_sync.base import CalendarEvent
    from pmo_agents.calendar_sync.tools import create_connection

    connection_id = create_connection(
        pg_conn, test_user["id"], "google",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600}, "user@gmail.com",
    )
    fake_calendar_client.scripted_events = [
        CalendarEvent(external_id="evt-1", title="Kickoff meeting", start_date=date(2026, 9, 20)),
    ]

    resp = client.post(f"/orgs/{org_id}/calendar/{connection_id}/sync-signal", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/orgs/{org_id}/today"

    row = pg_conn.execute(
        "SELECT source, body FROM inbox_messages WHERE org_id = %s", (org_id,)
    ).fetchone()
    assert row["source"] == "google_calendar"
    assert "Kickoff meeting" in row["body"]


def test_sync_calendar_signal_route_bogus_connection_id_404s(client, org_id):
    resp = client.post(
        f"/orgs/{org_id}/calendar/00000000-0000-0000-0000-000000000000/sync-signal",
    )
    assert resp.status_code == 404


def test_sources_page_email_section_empty_state(client, org_id):
    resp = client.get(f"/orgs/{org_id}/sources")
    assert resp.status_code == 200
    assert "One sign-in for mail, calendar and documents" in resp.text
    assert 'aria-label="Google Workspace source"' in resp.text
    assert 'aria-label="Microsoft 365 source"' in resp.text
    assert "Your accounts" not in resp.text


def test_sources_page_email_section_shows_sync_button_when_connected(client, pg_conn, org_id, test_user):
    from pmo_agents.email_sync.tools import create_connection

    create_connection(
        pg_conn, test_user["id"], "google",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600}, "user@gmail.com",
    )
    resp = client.get(f"/orgs/{org_id}/sources")
    assert resp.status_code == 200
    assert "Sync signals" in resp.text
    assert "user@gmail.com" in resp.text


def test_sync_email_signal_route_pulls_messages_into_inbox_messages(
    client, pg_conn, org_id, test_user, fake_email_client,
):
    from datetime import datetime, timezone

    from pmo_agents.email_sync.base import EmailMessage
    from pmo_agents.email_sync.tools import create_connection

    connection_id = create_connection(
        pg_conn, test_user["id"], "google",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600}, "user@gmail.com",
    )
    fake_email_client.scripted_messages = [
        EmailMessage(
            external_id="msg-1", subject="Kickoff meeting", sender="pm@example.com",
            body="Discuss scope.", occurred_at=datetime(2026, 9, 20, tzinfo=timezone.utc),
        ),
    ]

    resp = client.post(f"/orgs/{org_id}/email/{connection_id}/sync-signal", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/orgs/{org_id}/today"

    row = pg_conn.execute(
        "SELECT source, body FROM inbox_messages WHERE org_id = %s", (org_id,)
    ).fetchone()
    assert row["source"] == "google_email"
    assert "Kickoff meeting" in row["body"]


def test_sync_email_signal_route_bogus_connection_id_404s(client, org_id):
    resp = client.post(
        f"/orgs/{org_id}/email/00000000-0000-0000-0000-000000000000/sync-signal",
    )
    assert resp.status_code == 404

