"""Personal-only points ledger (confirmed with the user: no org-wide leaderboard, just a per-user
Ranking page). award_points does two things atomically: appends an immutable point_events row (the
real source of truth, mirrors orchestration_log/task_update_log's own audit-trail convention) and
bumps users.total_points -- a denormalized cache read by webapp/auth.py::get_current_user on every
authenticated request, so that ubiquitous query stays a plain column read, not a SUM aggregate.

Points are only ever awarded from webapp routes, which always have a real logged-in user["id"] in
scope -- never from CLI/Orchestrator-triggered agent runs, which have no user identity to
attribute points to. This is why some agent actions (e.g. CLI-only retrospective generation)
deliberately have no point value here: there is no user to credit.
"""

from __future__ import annotations

POINT_VALUES: dict[str, int] = {
    # Reviewing suggestions
    "task_update_approved": 10,
    "task_update_rejected": 10,
    "milestone_change_approved": 10,
    "milestone_change_rejected": 10,
    # Keeping data current
    "time_logged": 5,
    "budget_set": 15,
    "milestone_created": 5,
    # Closing the loop
    "issue_resolved": 20,
    "issue_wont_fix": 15,
    "project_closed": 50,
    # Communicating
    "update_generated": 10,
    # Learning (Sensei)
    "sensei_scenario_correct": 5,
    # The hidden text-adventure easter egg (one-time; see gamification/badges.py's secret_seeker)
    "secret_game_won": 25,
}


def award_points(conn, user_id: str, org_id: str, event_type: str, detail: str | None = None) -> int:
    """Returns the points actually awarded (0 for an unrecognized event_type -- fails soft, never
    raises, since a point award is a side effect of a real action succeeding, not something that
    should ever block or crash that action)."""
    points = POINT_VALUES.get(event_type)
    if points is None:
        return 0
    conn.execute(
        "INSERT INTO point_events (user_id, org_id, event_type, points, detail) VALUES (%s, %s, %s, %s, %s)",
        (user_id, org_id, event_type, points, detail),
    )
    conn.execute("UPDATE users SET total_points = total_points + %s WHERE id = %s", (points, user_id))
    return points


def fetch_point_history(conn, user_id: str, limit: int = 50) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM point_events WHERE user_id = %s ORDER BY created_at DESC LIMIT %s",
        (user_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def record_activity(conn, user_id: str, org_id: str, event_type: str, detail: str | None = None) -> int:
    """The one function webapp routes call: awards points, then re-checks badge eligibility --
    every route in this app that earns a point does both together, so this is the single call
    site rather than two, and a route can never award points while forgetting to check badges."""
    from pmo_agents.gamification.badges import check_and_award_badges  # avoid a circular import

    points = award_points(conn, user_id, org_id, event_type, detail)
    if points:
        total = conn.execute("SELECT total_points FROM users WHERE id = %s", (user_id,)).fetchone()["total_points"]
        check_and_award_badges(conn, user_id, total)
    return points
