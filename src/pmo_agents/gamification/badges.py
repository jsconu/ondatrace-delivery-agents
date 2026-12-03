"""A small, hand-authored badge catalog + deterministic, idempotent award-checking. Each check is
a plain COUNT query against the real point_events ledger -- no separate bookkeeping needed beyond
user_badges itself, since re-checking on every point award is cheap and user_badges' own primary
key makes a repeat award a safe no-op.

The badges table is self-seeding (_ensure_badge_catalog upserts BADGE_CATALOG on every call) rather
than needing a separate one-time setup script -- this keeps the feature fully self-contained: the
Python constant here is the single source of truth, and there is nothing an operator or a test
suite needs to remember to run first.
"""

from __future__ import annotations

BADGE_CATALOG = [
    {"key": "first_contact", "name": "First Contact",
     "description": "Earned your first points.", "icon_color": "#0f766e"},
    {"key": "suggestion_slayer", "name": "Suggestion Slayer",
     "description": "Reviewed 10 task-update or milestone-change suggestions.", "icon_color": "#0369a1"},
    {"key": "budget_boss", "name": "Budget Boss",
     "description": "Set a real budget on 3 different projects.", "icon_color": "#166534"},
    {"key": "issue_terminator", "name": "Issue Terminator",
     "description": "Resolved or marked won't-fix on 10 issues.", "icon_color": "#991b1b"},
    {"key": "closer", "name": "Closer",
     "description": "Closed your first project.", "icon_color": "#6d28d9"},
    {"key": "town_crier", "name": "Town Crier",
     "description": "Generated 5 project updates.", "icon_color": "#92400e"},
    {"key": "century_club", "name": "Century Club",
     "description": "Reached 100 total points.", "icon_color": "#a16207"},
    {"key": "secret_seeker", "name": "Secret Seeker",
     "description": "Found the hidden text adventure and claimed its treasure.", "icon_color": "#7c3aed"},
]


def _ensure_badge_catalog(conn) -> None:
    for b in BADGE_CATALOG:
        conn.execute(
            "INSERT INTO badges (key, name, description, icon_color) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (key) DO NOTHING",
            (b["key"], b["name"], b["description"], b["icon_color"]),
        )


def fetch_user_badges(conn, user_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT b.key, b.name, b.description, b.icon_color, ub.earned_at "
        "FROM user_badges ub JOIN badges b ON b.key = ub.badge_key "
        "WHERE ub.user_id = %s ORDER BY ub.earned_at DESC",
        (user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def next_unearned_badge(conn, user_id: str) -> dict | None:
    """The badge to surface as "here's what to aim for next" on Getting Started -- the first entry
    in BADGE_CATALOG's own declared order that this user has not yet earned, or None if every
    badge is already earned."""
    earned_keys = {b["key"] for b in fetch_user_badges(conn, user_id)}
    for b in BADGE_CATALOG:
        if b["key"] not in earned_keys:
            return b
    return None


def check_and_award_badges(conn, user_id: str, total_points: int) -> list[str]:
    """Called right after award_points. Returns the keys of any badge newly earned THIS call."""
    _ensure_badge_catalog(conn)

    already = {
        r["badge_key"] for r in conn.execute(
            "SELECT badge_key FROM user_badges WHERE user_id = %s", (user_id,)
        ).fetchall()
    }
    newly_earned: list[str] = []

    def maybe_award(key: str, condition: bool) -> None:
        if condition and key not in already:
            conn.execute(
                "INSERT INTO user_badges (user_id, badge_key) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (user_id, key),
            )
            newly_earned.append(key)

    def count_for(event_types: tuple[str, ...]) -> int:
        return conn.execute(
            "SELECT count(*) AS n FROM point_events WHERE user_id = %s AND event_type = ANY(%s)",
            (user_id, list(event_types)),
        ).fetchone()["n"]

    review_count = count_for((
        "task_update_approved", "task_update_rejected",
        "milestone_change_approved", "milestone_change_rejected",
    ))
    budget_projects = conn.execute(
        "SELECT count(DISTINCT detail) AS n FROM point_events WHERE user_id = %s AND event_type = 'budget_set'",
        (user_id,),
    ).fetchone()["n"]
    issue_count = count_for(("issue_resolved", "issue_wont_fix"))
    closed_count = count_for(("project_closed",))
    update_count = count_for(("update_generated",))
    secret_game_wins = count_for(("secret_game_won",))

    maybe_award("first_contact", total_points > 0)
    maybe_award("suggestion_slayer", review_count >= 10)
    maybe_award("budget_boss", budget_projects >= 3)
    maybe_award("issue_terminator", issue_count >= 10)
    maybe_award("closer", closed_count >= 1)
    maybe_award("town_crier", update_count >= 5)
    maybe_award("century_club", total_points >= 100)
    maybe_award("secret_seeker", secret_game_wins >= 1)

    return newly_earned
