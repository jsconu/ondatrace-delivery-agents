from pmo_agents.gamification.levels import (
    LEVEL_THRESHOLDS_SEED,
    MASCOT_SKIN_TONES,
    NON_ROBOT_THEMES,
    THRESHOLD_GROWTH_RATE,
    compute_user_level,
    fetch_unlocked_level,
    get_or_assign_skin_tone,
    get_or_assign_theme,
    level_for_points,
    points_to_next_level,
    threshold_for_level,
    win_quest,
)
from tests.fixtures.gamification_fixtures import seed_user


def test_level_for_points_thresholds():
    assert level_for_points(0) == 1
    assert level_for_points(149) == 1
    assert level_for_points(150) == 2
    assert level_for_points(399) == 2
    assert level_for_points(400) == 3


def test_threshold_for_level_matches_the_original_seed_values():
    for level, expected in enumerate(LEVEL_THRESHOLDS_SEED, start=1):
        assert threshold_for_level(level) == expected


def test_threshold_for_level_is_uncapped_and_keeps_getting_harder():
    """No maximum level -- threshold_for_level must answer for arbitrarily high levels, and each
    successive DELTA must be strictly larger than the last (the whole point of the fix: the
    original hand-picked deltas were actually shrinking in ratio, which this reverses)."""
    seed_len = len(LEVEL_THRESHOLDS_SEED)
    deltas = [
        threshold_for_level(level) - threshold_for_level(level - 1)
        for level in range(seed_len + 1, seed_len + 10)
    ]
    assert all(later > earlier for earlier, later in zip(deltas, deltas[1:]))
    # Compounds at (approximately) THRESHOLD_GROWTH_RATE per level, allowing for rounding.
    ratios = [later / earlier for earlier, later in zip(deltas, deltas[1:])]
    assert all(abs(ratio - THRESHOLD_GROWTH_RATE) < 0.01 for ratio in ratios)


def test_level_for_points_agrees_with_threshold_for_level_far_beyond_the_seed():
    """A property check, not a hardcoded level number -- correct regardless of the exact growth
    rate/rounding chosen: the returned level's own threshold must not exceed total_points, and the
    NEXT level's threshold must exceed it."""
    total_points = 999_999
    level = level_for_points(total_points)
    assert threshold_for_level(level) <= total_points
    assert threshold_for_level(level + 1) > total_points
    assert level > len(LEVEL_THRESHOLDS_SEED)  # confirms leveling genuinely continues past 5


def test_points_to_next_level_counts_down_and_never_maxes_out():
    assert points_to_next_level(0) == 150
    assert points_to_next_level(100) == 50
    # Uncapped -- even a huge point total still has a real, positive next-level distance.
    far_beyond_seed = points_to_next_level(threshold_for_level(len(LEVEL_THRESHOLDS_SEED) + 5))
    assert far_beyond_seed > 0


def test_level_1_is_always_robot_with_no_db_row(pg_conn):
    user_id = seed_user(pg_conn)
    theme = get_or_assign_theme(pg_conn, user_id, 1)
    assert theme == "robot"
    row = pg_conn.execute(
        "SELECT 1 FROM user_level_themes WHERE user_id = %s AND level = 1", (user_id,)
    ).fetchone()
    assert row is None


def test_level_2_gets_a_random_non_robot_theme_persisted(pg_conn):
    user_id = seed_user(pg_conn)
    theme = get_or_assign_theme(pg_conn, user_id, 2)
    assert theme in NON_ROBOT_THEMES

    # Calling again returns the SAME theme -- stable, not re-rolled.
    again = get_or_assign_theme(pg_conn, user_id, 2)
    assert again == theme


def test_themes_do_not_repeat_until_pool_exhausted(pg_conn):
    user_id = seed_user(pg_conn)
    assigned = set()
    for level in range(2, 2 + len(NON_ROBOT_THEMES)):
        assigned.add(get_or_assign_theme(pg_conn, user_id, level))
    assert assigned == set(NON_ROBOT_THEMES)


def test_get_or_assign_skin_tone_picks_from_the_real_pool_and_persists(pg_conn):
    user_id = seed_user(pg_conn)
    tone = get_or_assign_skin_tone(pg_conn, user_id)
    assert tone in MASCOT_SKIN_TONES

    # Calling again returns the SAME tone -- stable, not re-rolled on every call.
    again = get_or_assign_skin_tone(pg_conn, user_id)
    assert again == tone

    row = pg_conn.execute(
        "SELECT mascot_skin_tone FROM users WHERE id = %s", (user_id,)
    ).fetchone()
    assert row["mascot_skin_tone"] == tone


def test_get_or_assign_skin_tone_is_independent_per_user(pg_conn):
    """Not a hard guarantee two users always differ (it's a random pick from a small pool), but
    proves two users each get their OWN persisted tone rather than sharing one global value."""
    user_a = seed_user(pg_conn, email="gamer-a@example.com")
    user_b = seed_user(pg_conn, email="gamer-b@example.com")
    tone_a = get_or_assign_skin_tone(pg_conn, user_a)
    tone_b = get_or_assign_skin_tone(pg_conn, user_b)
    assert tone_a in MASCOT_SKIN_TONES
    assert tone_b in MASCOT_SKIN_TONES

    row_a = pg_conn.execute("SELECT mascot_skin_tone FROM users WHERE id = %s", (user_a,)).fetchone()
    row_b = pg_conn.execute("SELECT mascot_skin_tone FROM users WHERE id = %s", (user_b,)).fetchone()
    assert row_a["mascot_skin_tone"] == tone_a
    assert row_b["mascot_skin_tone"] == tone_b


def test_compute_user_level_includes_a_real_skin_tone(pg_conn):
    user_id = seed_user(pg_conn)
    result = compute_user_level(pg_conn, user_id, total_points=0)
    assert result["skin_tone"] in MASCOT_SKIN_TONES


def test_compute_user_level_with_no_quest_won_stays_robot_but_flags_a_pending_theme(pg_conn):
    """200 points qualifies for Level 2, but the ACTIVE theme stays robot until the quest is won --
    confirmed with the user: reaching a threshold reveals a theme, it doesn't activate it."""
    user_id = seed_user(pg_conn)
    result = compute_user_level(pg_conn, user_id, 200)
    assert result["points_level"] == 2
    assert result["unlocked_level"] == 1
    assert result["theme"] == "robot"
    assert result["pending_level"] == 2
    assert result["pending_theme"] in NON_ROBOT_THEMES
    assert result["total_points"] == 200
    assert result["level_start_points"] == 150
    assert result["points_to_next"] == 200


def test_compute_user_level_after_winning_the_quest_activates_the_theme(pg_conn):
    user_id = seed_user(pg_conn)
    compute_user_level(pg_conn, user_id, 200)  # assigns (but doesn't unlock) Level 2's theme
    win_quest(pg_conn, user_id, 2)

    result = compute_user_level(pg_conn, user_id, 200)
    assert result["unlocked_level"] == 2
    assert result["theme"] in NON_ROBOT_THEMES
    assert result["pending_level"] is None
    assert result["pending_theme"] is None


def test_fetch_unlocked_level_defaults_to_one(pg_conn):
    user_id = seed_user(pg_conn)
    assert fetch_unlocked_level(pg_conn, user_id) == 1


def test_win_quest_rejects_skipping_ahead(pg_conn):
    user_id = seed_user(pg_conn)
    compute_user_level(pg_conn, user_id, 500)  # qualifies for Level 3, assigns Level 2's theme too
    result = win_quest(pg_conn, user_id, 3)  # Level 2 was never won -- can't jump straight to 3
    assert result["unlocked"] is False
    assert fetch_unlocked_level(pg_conn, user_id) == 1


def test_win_quest_rejects_a_level_never_reached(pg_conn):
    user_id = seed_user(pg_conn)
    result = win_quest(pg_conn, user_id, 2)  # 0 points -- Level 2's theme was never even assigned
    assert result["unlocked"] is False


def test_win_quest_is_idempotent(pg_conn):
    user_id = seed_user(pg_conn)
    compute_user_level(pg_conn, user_id, 200)
    first = win_quest(pg_conn, user_id, 2)
    assert first == {"unlocked": True, "already_unlocked": False}
    second = win_quest(pg_conn, user_id, 2)
    assert second == {"unlocked": True, "already_unlocked": True}
