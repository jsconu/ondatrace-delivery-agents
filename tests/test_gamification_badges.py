from pmo_agents.gamification.badges import (
    check_and_award_badges,
    fetch_user_badges,
    next_unearned_badge,
)
from pmo_agents.gamification.points import award_points
from tests.fixtures.gamification_fixtures import seed_user


def test_first_contact_badge_awarded_once_any_points_exist(pg_conn, org_id):
    user_id = seed_user(pg_conn)
    award_points(pg_conn, user_id, org_id, "time_logged")
    newly = check_and_award_badges(pg_conn, user_id, total_points=5)
    assert "first_contact" in newly

    # Calling again is a safe no-op -- no duplicate, nothing "newly earned" a second time.
    again = check_and_award_badges(pg_conn, user_id, total_points=5)
    assert "first_contact" not in again


def test_suggestion_slayer_requires_ten_reviews(pg_conn, org_id):
    user_id = seed_user(pg_conn)
    for _ in range(9):
        award_points(pg_conn, user_id, org_id, "task_update_approved")
    assert "suggestion_slayer" not in check_and_award_badges(pg_conn, user_id, total_points=90)

    award_points(pg_conn, user_id, org_id, "task_update_approved")
    assert "suggestion_slayer" in check_and_award_badges(pg_conn, user_id, total_points=100)


def test_budget_boss_requires_three_distinct_projects(pg_conn, org_id):
    user_id = seed_user(pg_conn)
    award_points(pg_conn, user_id, org_id, "budget_set", detail="proj-1")
    award_points(pg_conn, user_id, org_id, "budget_set", detail="proj-1")  # same project again
    assert "budget_boss" not in check_and_award_badges(pg_conn, user_id, total_points=30)

    award_points(pg_conn, user_id, org_id, "budget_set", detail="proj-2")
    award_points(pg_conn, user_id, org_id, "budget_set", detail="proj-3")
    assert "budget_boss" in check_and_award_badges(pg_conn, user_id, total_points=60)


def test_century_club_requires_100_total_points(pg_conn, org_id):
    user_id = seed_user(pg_conn)
    assert "century_club" not in check_and_award_badges(pg_conn, user_id, total_points=99)
    assert "century_club" in check_and_award_badges(pg_conn, user_id, total_points=100)


def test_fetch_user_badges_returns_earned_badges_with_metadata(pg_conn, org_id):
    user_id = seed_user(pg_conn)
    check_and_award_badges(pg_conn, user_id, total_points=100)
    badges = fetch_user_badges(pg_conn, user_id)
    keys = {b["key"] for b in badges}
    assert "century_club" in keys
    century = next(b for b in badges if b["key"] == "century_club")
    assert century["name"] == "Century Club"


def test_next_unearned_badge_returns_first_catalog_order_not_yet_earned(pg_conn):
    user_id = seed_user(pg_conn)
    upcoming = next_unearned_badge(pg_conn, user_id)
    assert upcoming is not None
    assert upcoming["key"] == "first_contact"  # nothing earned yet -- the very first in the catalog


def test_next_unearned_badge_is_none_once_everything_earned(pg_conn, org_id):
    user_id = seed_user(pg_conn)
    for _ in range(10):
        award_points(pg_conn, user_id, org_id, "task_update_approved")
    for _ in range(3):
        award_points(pg_conn, user_id, org_id, "budget_set", detail=f"proj-{_}")
    for _ in range(10):
        award_points(pg_conn, user_id, org_id, "issue_resolved")
    award_points(pg_conn, user_id, org_id, "project_closed")
    for _ in range(5):
        award_points(pg_conn, user_id, org_id, "update_generated")
    award_points(pg_conn, user_id, org_id, "secret_game_won")

    total = pg_conn.execute("SELECT total_points FROM users WHERE id = %s", (user_id,)).fetchone()["total_points"]
    check_and_award_badges(pg_conn, user_id, total_points=total)
    assert next_unearned_badge(pg_conn, user_id) is None
