from pmo_agents.connectors.tools import create_org_connector
from tests.fixtures.portfolio_fixtures import seed_project


def test_connectors_page_empty_state(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/connectors")
    assert resp.status_code == 200
    assert "No connectors set up for this project yet." in resp.text
    assert "Connect Slack" in resp.text


def test_connectors_page_shows_connected_slack_workspace_and_channel(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    create_org_connector(
        pg_conn, org_id, project_id, "slack_comms", "comms",
        config={"channel_id": "C1", "channel_name": "general"},
        credentials={"bot_token": "xoxb-fake", "team_name": "Fake Team"},
        enabled=True, display_name="Slack – Fake Team",
    )

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/connectors")
    assert resp.status_code == 200
    assert "Fake Team" in resp.text
    assert "general" in resp.text
    assert "connected" in resp.text
    # Never render the raw credential.
    assert "xoxb-fake" not in resp.text


def test_connectors_page_shows_setup_incomplete_for_a_disabled_connector(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    connector_id = create_org_connector(
        pg_conn, org_id, project_id, "slack_comms", "comms",
        credentials={"bot_token": "xoxb-fake"}, enabled=False,
    )

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/connectors")
    assert resp.status_code == 200
    assert "setup incomplete" in resp.text
    assert f"/connectors/{connector_id}/slack/choose-channel" in resp.text


def test_connectors_page_bogus_project_id_404s(client, org_id):
    resp = client.get(f"/orgs/{org_id}/projects/00000000-0000-0000-0000-000000000000/connectors")
    assert resp.status_code == 404


def test_connectors_page_org_without_access_returns_403(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    resp = client.get(f"/orgs/00000000-0000-0000-0000-000000000000/projects/{project_id}/connectors")
    assert resp.status_code == 403


def test_disconnect_removes_the_connector(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    connector_id = create_org_connector(
        pg_conn, org_id, project_id, "slack_comms", "comms",
        credentials={"bot_token": "xoxb-fake"}, enabled=True,
    )

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/connectors/{connector_id}/disconnect", follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/orgs/{org_id}/projects/{project_id}/connectors"

    row = pg_conn.execute("SELECT 1 AS x FROM org_connectors WHERE id = %s", (connector_id,)).fetchone()
    assert row is None


def test_a_plain_member_gets_403_disconnecting_the_org_level_connector(member_client, org_id, pg_conn):
    """The org-level ('signal') connector disconnect route is Owner-only (Phase 56) -- the
    project-scoped disconnect route above is untouched, still require_org_access."""
    connector_id = create_org_connector(pg_conn, org_id, None, "slack_signal", "signal", enabled=False)
    resp = member_client.post(f"/orgs/{org_id}/connectors/{connector_id}/disconnect")
    assert resp.status_code == 403


def _jira(pg_conn, org_id, project_id):
    connector_id = create_org_connector(
        pg_conn, org_id, project_id, "jira_cloud_ppm", "ppm",
        config={"site_url": "https://acme.atlassian.net", "project_key": "PLAT"},
        credentials={"email": "a@acme.example", "api_token": "secret-token"}, enabled=True, display_name="Jira PLAT",
    )
    pg_conn.execute("UPDATE org_connectors SET last_synced_at = now() - interval '2 hours' WHERE id = %s", (connector_id,))
    return connector_id


def _sync_run(pg_conn, org_id, connector_id, status, error=None, minutes_ago=0):
    pg_conn.execute(
        "INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, error) "
        "VALUES ('connector_sync', %s, %s, %s, now() - make_interval(mins => %s), now(), %s)",
        (str(connector_id), org_id, status, minutes_ago, error),
    )


def test_a_connector_whose_background_sync_fails_says_why(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    connector_id = _jira(pg_conn, org_id, project_id)
    _sync_run(pg_conn, org_id, connector_id, "failed",
              "ConnectorError: Jira turned down the sign-in. Check the email, API token and project access.")

    page = client.get(f"/orgs/{org_id}/projects/{project_id}/connectors").text

    assert "sync failing" in page and "Jira turned down the sign-in." in page and "ConnectorError" not in page
    assert "Last good sync" in page and "secret-token" not in page


def test_a_healthy_connector_says_when_it_last_synced(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    connector_id = _jira(pg_conn, org_id, project_id)
    _sync_run(pg_conn, org_id, connector_id, "failed", "ConnectorError: blip", minutes_ago=15)
    _sync_run(pg_conn, org_id, connector_id, "succeeded")   # newer, so the failure has cleared

    page = client.get(f"/orgs/{org_id}/projects/{project_id}/connectors").text

    assert "sync failing" not in page and "Synced " in page


def test_an_unexpected_sync_failure_shows_a_plain_line_not_the_raw_error(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    connector_id = _jira(pg_conn, org_id, project_id)
    _sync_run(pg_conn, org_id, connector_id, "failed", "UniqueViolation: duplicate key value DETAIL: Key (x)=(secret-ish)")

    page = client.get(f"/orgs/{org_id}/projects/{project_id}/connectors").text

    assert "didn&#39;t finish" in page or "didn't finish" in page
    assert "secret-ish" not in page and "UniqueViolation" not in page
