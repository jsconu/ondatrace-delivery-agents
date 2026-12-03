from pmo_agents.notifications.tools import (
    create_milestone_stress_notification,
    create_milestone_success_notification,
)
from pmo_agents.schedule.tools import create_milestone
from tests.fixtures.portfolio_fixtures import seed_project


def _seed_stress_notification(conn, org_id, project_id):
    milestone_id = create_milestone(conn, project_id, "Launch")
    return create_milestone_stress_notification(
        conn, org_id, project_id, {"id": milestone_id, "name": "Launch", "target_date": "2026-06-01"}, 5,
    )


def test_notifications_view_lists_notification(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    _seed_stress_notification(pg_conn, org_id, project_id)

    resp = client.get(f"/orgs/{org_id}/notifications")
    assert resp.status_code == 200
    assert "Milestone approaching" in resp.text
    assert "badge-milestone_stress" in resp.text
    assert "badge-unread" in resp.text


def test_notifications_view_empty_state(client, org_id):
    resp = client.get(f"/orgs/{org_id}/notifications")
    assert resp.status_code == 200
    assert "No notifications for this org" in resp.text


def test_notifications_view_status_filter(client, pg_conn, org_id):
    """Notifications now render on /today (merged, see daily_focus.py) -- a 303 redirect from the
    old /notifications URL drops any query string, so the filter is exercised on the real,
    current URL/param name (?notification_status=) directly, not the old page."""
    project_id = seed_project(pg_conn, org_id, "Project One")
    result = _seed_stress_notification(pg_conn, org_id, project_id)
    pg_conn.execute("UPDATE notifications SET status = 'read' WHERE id = %s", (result["id"],))

    unread_resp = client.get(f"/orgs/{org_id}/today?notification_status=unread")
    assert "No notifications for this org matching that filter yet." in unread_resp.text

    read_resp = client.get(f"/orgs/{org_id}/today?notification_status=read")
    assert "Milestone approaching" in read_resp.text


def test_mark_read_route_updates_status(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    result = _seed_stress_notification(pg_conn, org_id, project_id)

    resp = client.post(f"/orgs/{org_id}/notifications/{result['id']}/read")
    assert resp.status_code == 200  # follows the redirect

    row = pg_conn.execute(
        "SELECT status FROM notifications WHERE id = %s", (result["id"],)
    ).fetchone()
    assert row["status"] == "read"


def test_dismiss_route_updates_status(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    result = _seed_stress_notification(pg_conn, org_id, project_id)

    resp = client.post(f"/orgs/{org_id}/notifications/{result['id']}/dismiss")
    assert resp.status_code == 200

    row = pg_conn.execute(
        "SELECT status FROM notifications WHERE id = %s", (result["id"],)
    ).fetchone()
    assert row["status"] == "dismissed"


def test_mark_read_route_bogus_notification_id_404(client, org_id):
    resp = client.post(f"/orgs/{org_id}/notifications/00000000-0000-0000-0000-000000000000/read")
    assert resp.status_code == 404


def test_notifications_view_shows_milestone_success_kind(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    milestone_id = create_milestone(pg_conn, project_id, "Launch")
    create_milestone_success_notification(pg_conn, org_id, project_id, {"id": milestone_id, "name": "Launch"})

    resp = client.get(f"/orgs/{org_id}/notifications")
    assert resp.status_code == 200
    assert "badge-milestone_success" in resp.text
    assert "Milestone completed" in resp.text


def _seed_digest(conn, org_id, title="Weekly digest", body="Everything is on track."):
    row = conn.execute(
        "INSERT INTO notifications (org_id, kind, period_type, period_start, period_end, title, body) "
        "VALUES (%s, 'digest', 'weekly', now() - interval '7 days', now(), %s, %s) RETURNING id",
        (org_id, title, body),
    ).fetchone()
    return str(row["id"])


def test_export_notification_doc_creates_a_real_doc_and_redirects_with_link(
    client, pg_conn, org_id, test_user, fake_docs_client,
):
    from pmo_agents.docs_export.tools import create_connection

    connection_id = create_connection(
        pg_conn, test_user["id"], "google",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600}, "user@gmail.com",
    )
    notification_id = _seed_digest(pg_conn, org_id)

    resp = client.post(
        f"/orgs/{org_id}/notifications/{notification_id}/export-doc/{connection_id}", follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"].startswith(f"/orgs/{org_id}/today?doc_exported=")
    assert len(fake_docs_client.created_documents) == 1
    assert fake_docs_client.created_documents[0]["title"] == "Weekly digest"

    row = pg_conn.execute(
        "SELECT source_type, source_id FROM doc_exports WHERE user_docs_connection_id = %s", (connection_id,)
    ).fetchone()
    assert row["source_type"] == "digest"
    assert row["source_id"] == notification_id


def test_export_notification_doc_404s_for_non_digest_notification(client, pg_conn, org_id, test_user):
    from pmo_agents.docs_export.tools import create_connection

    connection_id = create_connection(
        pg_conn, test_user["id"], "google",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600}, "user@gmail.com",
    )
    project_id = seed_project(pg_conn, org_id, "Project One")
    result = _seed_stress_notification(pg_conn, org_id, project_id)

    resp = client.post(f"/orgs/{org_id}/notifications/{result['id']}/export-doc/{connection_id}")
    assert resp.status_code == 404


def test_export_notification_doc_bogus_notification_id_404s(client, pg_conn, org_id, test_user):
    from pmo_agents.docs_export.tools import create_connection

    connection_id = create_connection(
        pg_conn, test_user["id"], "google",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600}, "user@gmail.com",
    )
    resp = client.post(
        f"/orgs/{org_id}/notifications/00000000-0000-0000-0000-000000000000/export-doc/{connection_id}",
    )
    assert resp.status_code == 404


def test_today_page_shows_export_button_for_digest_when_docs_connected(client, pg_conn, org_id, test_user):
    from pmo_agents.docs_export.tools import create_connection

    create_connection(
        pg_conn, test_user["id"], "google",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600}, "user@gmail.com",
    )
    _seed_digest(pg_conn, org_id)

    resp = client.get(f"/orgs/{org_id}/today")
    assert resp.status_code == 200
    assert "Export to Google Doc" in resp.text
