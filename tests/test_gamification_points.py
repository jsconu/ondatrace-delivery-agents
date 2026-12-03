from pmo_agents.gamification.points import award_points, fetch_point_history, record_activity
from tests.fixtures.gamification_fixtures import seed_user


def test_award_points_inserts_event_and_bumps_total(pg_conn, org_id):
    user_id = seed_user(pg_conn)
    points = award_points(pg_conn, user_id, org_id, "task_update_approved", detail="proj-1")
    assert points == 10

    total = pg_conn.execute("SELECT total_points FROM users WHERE id = %s", (user_id,)).fetchone()
    assert total["total_points"] == 10

    history = fetch_point_history(pg_conn, user_id)
    assert len(history) == 1
    assert history[0]["event_type"] == "task_update_approved"
    assert history[0]["detail"] == "proj-1"


def test_award_points_accumulates_across_multiple_events(pg_conn, org_id):
    user_id = seed_user(pg_conn)
    award_points(pg_conn, user_id, org_id, "issue_resolved")
    award_points(pg_conn, user_id, org_id, "issue_wont_fix")

    total = pg_conn.execute("SELECT total_points FROM users WHERE id = %s", (user_id,)).fetchone()
    assert total["total_points"] == 35  # 20 + 15


def test_award_points_unrecognized_event_type_is_a_safe_no_op(pg_conn, org_id):
    user_id = seed_user(pg_conn)
    points = award_points(pg_conn, user_id, org_id, "not_a_real_event")
    assert points == 0
    total = pg_conn.execute("SELECT total_points FROM users WHERE id = %s", (user_id,)).fetchone()
    assert total["total_points"] == 0
    assert fetch_point_history(pg_conn, user_id) == []


def test_record_activity_awards_points_and_checks_badges(pg_conn, org_id):
    user_id = seed_user(pg_conn)
    points = record_activity(pg_conn, user_id, org_id, "issue_resolved")
    assert points == 20

    badge = pg_conn.execute(
        "SELECT 1 FROM user_badges WHERE user_id = %s AND badge_key = 'first_contact'", (user_id,)
    ).fetchone()
    assert badge is not None
