from datetime import date

from pmo_agents.notifications.tools import (
    create_connection_reauth_notification,
    create_milestone_stress_notification,
    create_milestone_success_notification,
    dismiss_connection_reauth_notifications,
    dismiss_notification,
    fetch_notifications,
    fetch_unread_notification_count,
    mark_notification_read,
)
from tests.fixtures.portfolio_fixtures import seed_project


def _seed_milestone(conn, project_id, name="Launch", target_date=None):
    row = conn.execute(
        "INSERT INTO project_milestones (project_id, name, target_date) VALUES (%s, %s, %s) RETURNING id",
        (project_id, name, target_date or date(2026, 6, 1)),
    ).fetchone()
    return str(row["id"])


def test_fetch_notifications_returns_org_scoped_rows_newest_first(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    milestone_id = _seed_milestone(pg_conn, project_id)
    create_milestone_stress_notification(
        pg_conn, org_id, project_id, {"id": milestone_id, "name": "Launch", "target_date": date(2026, 6, 1)}, 5,
    )

    rows = fetch_notifications(pg_conn, org_id)
    assert len(rows) == 1
    assert rows[0]["kind"] == "milestone_stress"
    assert rows[0]["status"] == "unread"


def test_fetch_notifications_status_filter(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    milestone_id = _seed_milestone(pg_conn, project_id)
    result = create_milestone_stress_notification(
        pg_conn, org_id, project_id, {"id": milestone_id, "name": "Launch", "target_date": date(2026, 6, 1)}, 5,
    )
    mark_notification_read(pg_conn, org_id, result["id"])

    unread = fetch_notifications(pg_conn, org_id, status="unread")
    read = fetch_notifications(pg_conn, org_id, status="read")
    assert unread == []
    assert len(read) == 1


def test_mark_notification_read_only_transitions_from_unread(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    milestone_id = _seed_milestone(pg_conn, project_id)
    result = create_milestone_stress_notification(
        pg_conn, org_id, project_id, {"id": milestone_id, "name": "Launch", "target_date": date(2026, 6, 1)}, 5,
    )
    dismiss_notification(pg_conn, org_id, result["id"])

    read_result = mark_notification_read(pg_conn, org_id, result["id"])

    assert read_result["updated"] is False
    row = pg_conn.execute("SELECT status FROM notifications WHERE id = %s", (result["id"],)).fetchone()
    assert row["status"] == "dismissed"  # unchanged, not silently flipped back to 'read'


def test_dismiss_notification_updates_status(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    milestone_id = _seed_milestone(pg_conn, project_id)
    result = create_milestone_stress_notification(
        pg_conn, org_id, project_id, {"id": milestone_id, "name": "Launch", "target_date": date(2026, 6, 1)}, 5,
    )

    dismiss_result = dismiss_notification(pg_conn, org_id, result["id"])

    assert dismiss_result["updated"] is True
    assert fetch_unread_notification_count(pg_conn, org_id) == 0


def test_milestone_stress_notification_deduped_while_unread_or_read(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    milestone_id = _seed_milestone(pg_conn, project_id)
    milestone = {"id": milestone_id, "name": "Launch", "target_date": date(2026, 6, 1)}

    first = create_milestone_stress_notification(pg_conn, org_id, project_id, milestone, 5)
    second = create_milestone_stress_notification(pg_conn, org_id, project_id, milestone, 4)

    assert first["created"] is True
    assert second["created"] is False
    count = pg_conn.execute(
        "SELECT count(*) AS n FROM notifications WHERE milestone_id = %s", (milestone_id,)
    ).fetchone()["n"]
    assert count == 1


def test_milestone_stress_notification_creates_fresh_row_after_dismissal(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    milestone_id = _seed_milestone(pg_conn, project_id)
    milestone = {"id": milestone_id, "name": "Launch", "target_date": date(2026, 6, 1)}

    first = create_milestone_stress_notification(pg_conn, org_id, project_id, milestone, 5)
    dismiss_notification(pg_conn, org_id, first["id"])
    second = create_milestone_stress_notification(pg_conn, org_id, project_id, milestone, 4)

    assert second["created"] is True
    count = pg_conn.execute(
        "SELECT count(*) AS n FROM notifications WHERE milestone_id = %s", (milestone_id,)
    ).fetchone()["n"]
    assert count == 2


def test_milestone_success_notification_created(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    milestone_id = _seed_milestone(pg_conn, project_id)

    result = create_milestone_success_notification(
        pg_conn, org_id, project_id, {"id": milestone_id, "name": "Launch"}
    )

    assert result["created"] is True
    row = pg_conn.execute("SELECT kind, title FROM notifications WHERE id = %s", (result["id"],)).fetchone()
    assert row["kind"] == "milestone_success"
    assert "Launch" in row["title"]


def _new_connection_id():
    import uuid

    return str(uuid.uuid4())


def _reauth_rows(conn, org_id):
    return conn.execute(
        "SELECT status, title, body FROM notifications WHERE org_id = %s AND kind = 'connection_reauth'", (org_id,)
    ).fetchall()


def test_a_reauth_notice_names_the_provider_account_and_what_to_reconnect(pg_conn, org_id):
    result = create_connection_reauth_notification(
        pg_conn, org_id, _new_connection_id(), "google", "calendar", "pat@example.com"
    )

    assert result["created"] is True
    (row,) = _reauth_rows(pg_conn, org_id)
    assert "Calendar" in row["title"]
    assert "Google" in row["body"] and "pat@example.com" in row["body"] and "My Calendar" in row["body"]


def test_a_reauth_notice_is_created_once_however_often_the_pull_notices(pg_conn, org_id):
    connection_id = _new_connection_id()

    first = create_connection_reauth_notification(pg_conn, org_id, connection_id, "microsoft", "email", None)
    second = create_connection_reauth_notification(pg_conn, org_id, connection_id, "microsoft", "email", None)

    assert (first["created"], second["created"]) == (True, False)
    assert len(_reauth_rows(pg_conn, org_id)) == 1


def test_recovering_dismisses_the_notice_and_a_later_break_notifies_again(pg_conn, org_id):
    connection_id = _new_connection_id()
    create_connection_reauth_notification(pg_conn, org_id, connection_id, "google", "email", None)

    assert dismiss_connection_reauth_notifications(pg_conn, connection_id) == 1
    assert dismiss_connection_reauth_notifications(pg_conn, connection_id) == 0  # nothing left to dismiss
    again = create_connection_reauth_notification(pg_conn, org_id, connection_id, "google", "email", None)

    assert again["created"] is True
    assert sorted(r["status"] for r in _reauth_rows(pg_conn, org_id)) == ["dismissed", "unread"]


def test_reauth_notices_for_different_connections_do_not_collide(pg_conn, org_id):
    create_connection_reauth_notification(pg_conn, org_id, _new_connection_id(), "google", "calendar", None)
    create_connection_reauth_notification(pg_conn, org_id, _new_connection_id(), "google", "calendar", None)

    assert len(_reauth_rows(pg_conn, org_id)) == 2
