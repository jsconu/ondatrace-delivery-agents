"""Level thresholds + the theme engine. Level 1 is always the "robot" theme (the mascot already
built across the app) -- every level above that gets a theme RANDOMLY assigned from an unused pool
the first time a user's points reach it, then locked in permanently for that user (see
user_level_themes). Per the user's own framing ("randomly generate a new level any time someone
gets to the point threshold"): a level itself is just a point threshold, but its visual/quote
THEME is the part that actually varies and surprises, without resorting to real generative art
(which this codebase's own engineering values -- deterministic, explainable, no unreliable AI
output shipped raw -- would not tolerate). Seven theme packs exist today (robot, action_figure,
arcade, superhero, fantasy/wizard, pop_star, philosopher); add a new one by adding one entry to
NON_ROBOT_THEMES plus its mascot markup/quotes in base.html/mascot_quotes.py -- no redesign of
this module needed. get_or_assign_theme's own cycling ("no repeats until every theme has been used
at least once, then cycles") already handles an arbitrary number of levels on its own -- level 9
just re-uses one of these 6 in a fresh random order, no new code needed there for leveling to keep
going past the theme count.

A theme being ASSIGNED (points-eligible) and a theme being ACTIVE (usable as the real mascot/PDF
theme) are two different things (confirmed with the user): reaching a level's point threshold only
reveals which theme is waiting -- the mascot/PDF export keep showing the last theme the user
actually UNLOCKED until they win that level's quest (a shared Atari-Adventure-style maze crawl,
re-skinned per theme -- see webapp/routes/quest.py). This is why compute_user_level below returns
both `points_level` (what your points qualify for) and `unlocked_level`/`theme` (what's actually
active), plus `pending_level`/`pending_theme` when the two disagree.

Leveling is UNCAPPED (confirmed with the user, who wants it to keep getting harder over time
rather than plateauing at a fixed ceiling): LEVEL_THRESHOLDS_SEED holds the 5 original, hand-picked
thresholds unchanged (so no existing user's current level/progress shifts under them), and
threshold_for_level() extends the sequence forever beyond that via THRESHOLD_GROWTH_RATE. That
growth rate is DELIBERATELY a plain, non-decreasing geometric multiplier -- the original 4 hand-
picked deltas (150, 250, 400, 600) actually had a SHRINKING ratio (1.667, 1.6, 1.5), meaning each
successive level was getting relatively *easier* to reach; a constant 1.6x compounding delta
reverses that, so the climb keeps getting harder, not easier, the further a user goes.
"""

from __future__ import annotations

import random
from functools import lru_cache

LEVEL_THRESHOLDS_SEED = [0, 150, 400, 800, 1400]  # levels 1-5, unchanged from the original design
THRESHOLD_GROWTH_RATE = 1.6  # each level's point delta beyond the seed is 1.6x the previous delta

NON_ROBOT_THEMES = ["action_figure", "arcade", "superhero", "fantasy", "pop_star", "philosopher"]

# Reused by the project/portfolio status PDF exports (webapp/routes/projects.py,
# webapp/routes/portfolio.py) when a viewer opts into the "include my theme" toggle -- a smaller,
# independently-maintained set from base.html's own client-side JS quote pools (that duplication is
# already this codebase's norm across the JS/Python boundary, e.g. the marketing site's own quotes).
THEME_DISPLAY = {
    "robot": {
        "label": "ROBOT MODE", "color": "#0f766e",
        "quotes": [
            "Assembled from ten specialists. Nothing here is guessed.",
            "Reporting the facts, not the vibes.",
        ],
    },
    "action_figure": {
        "label": "ACTION HERO MODE", "color": "#dc2626",
        "quotes": [
            "By the power of clean data, this report is accurate.",
            "Knowing is half the battle. This report is the other half.",
        ],
    },
    "arcade": {
        "label": "ARCADE MODE", "color": "#166534",
        "quotes": [
            "High score: zero surprises in this report.",
            "Level cleared. Continue reading for the full breakdown.",
        ],
    },
    "superhero": {
        "label": "SUPERHERO MODE", "color": "#1d4ed8",
        "quotes": [
            "With great data comes a great report.",
            "Saving the day, one accurate status at a time.",
        ],
    },
    "fantasy": {
        "label": "WIZARD MODE", "color": "#4c1d95",
        "quotes": [
            "A wizard's report arrives precisely when it means to.",
            "Speak friend, and the truth about this project is revealed.",
        ],
    },
    "pop_star": {
        "label": "POP STAR MODE", "color": "#db2777",
        "quotes": [
            "This report is going platinum.",
            "No drama, just the hits: the real status.",
        ],
    },
    "philosopher": {
        "label": "PHILOSOPHER MODE", "color": "#a16207",
        "quotes": [
            "The unexamined project is not worth shipping.",
            "Know thy status.",
        ],
    },
}


def pick_theme_quote(theme: str) -> str:
    display = THEME_DISPLAY.get(theme, THEME_DISPLAY["robot"])
    return random.choice(display["quotes"])


@lru_cache(maxsize=None)
def threshold_for_level(level: int) -> int:
    """The point total required to REACH `level` (1-indexed, same convention as the old fixed
    list). Returns the original hand-picked value for levels 1-5; for anything higher, keeps
    compounding the last known delta by THRESHOLD_GROWTH_RATE, uncapped -- there is no maximum
    level. Cached since it's a pure function of an integer and callers (progress-bar math on every
    page load) can otherwise recompute the whole delta chain repeatedly for the same level."""
    if level <= len(LEVEL_THRESHOLDS_SEED):
        return LEVEL_THRESHOLDS_SEED[level - 1]

    threshold = LEVEL_THRESHOLDS_SEED[-1]
    delta = LEVEL_THRESHOLDS_SEED[-1] - LEVEL_THRESHOLDS_SEED[-2]
    for _ in range(level - len(LEVEL_THRESHOLDS_SEED)):
        delta = round(delta * THRESHOLD_GROWTH_RATE)
        threshold += delta
    return threshold


def level_for_points(total_points: int) -> int:
    level = 1
    while threshold_for_level(level + 1) <= total_points:
        level += 1
    return level


def points_to_next_level(total_points: int) -> int:
    """Always a real, positive number -- leveling is uncapped, so there is always a next level."""
    current = level_for_points(total_points)
    return threshold_for_level(current + 1) - total_points


def get_or_assign_theme(conn, user_id: str, level: int) -> str:
    """Level 1 is always "robot", never a row in user_level_themes. For level > 1, returns the
    already-assigned theme if one exists for this user+level, otherwise randomly picks one from
    the themes NOT already assigned to this user at any level (no repeats until every theme has
    been used at least once, then cycles), persists it, and returns it. Re-reads after the
    ON CONFLICT DO NOTHING insert rather than trusting the locally-computed value, so two
    concurrent requests both reaching a new level for the first time can never disagree about
    which theme actually got stored."""
    if level <= 1:
        return "robot"

    existing = conn.execute(
        "SELECT theme_key FROM user_level_themes WHERE user_id = %s AND level = %s",
        (user_id, level),
    ).fetchone()
    if existing is not None:
        return existing["theme_key"]

    used_rows = conn.execute(
        "SELECT theme_key FROM user_level_themes WHERE user_id = %s", (user_id,)
    ).fetchall()
    used = {r["theme_key"] for r in used_rows}
    available = [t for t in NON_ROBOT_THEMES if t not in used] or list(NON_ROBOT_THEMES)
    theme = random.choice(available)

    conn.execute(
        "INSERT INTO user_level_themes (user_id, level, theme_key) VALUES (%s, %s, %s) "
        "ON CONFLICT (user_id, level) DO NOTHING",
        (user_id, level, theme),
    )
    row = conn.execute(
        "SELECT theme_key FROM user_level_themes WHERE user_id = %s AND level = %s",
        (user_id, level),
    ).fetchone()
    return row["theme_key"]


# A realistic light-to-dark range for the 5 humanoid mascot themes' skin (Robot and Arcade have no
# visible skin, so this never applies to them). Assigned once per user via get_or_assign_skin_tone
# below, not fixed per theme -- so two different users who both unlock, say, Superhero can see two
# different tones, and the same user keeps their own tone across every theme they go on to unlock.
MASCOT_SKIN_TONES = ["#f5d0a9", "#e0ac69", "#c68642", "#8d5524", "#6b4226"]


def get_or_assign_skin_tone(conn, user_id: str) -> str:
    """Randomly picks one of MASCOT_SKIN_TONES the first time a user needs one, then locks it in
    permanently on the users row -- the same randomize-once-and-persist pattern get_or_assign_theme
    already uses for level themes, just per-user instead of per-(user, level). Re-reads after the
    conditional UPDATE rather than trusting the locally-picked value, so two concurrent requests
    for a brand-new user can never disagree about which tone actually got stored."""
    row = conn.execute("SELECT mascot_skin_tone FROM users WHERE id = %s", (user_id,)).fetchone()
    if row is not None and row["mascot_skin_tone"]:
        return row["mascot_skin_tone"]

    tone = random.choice(MASCOT_SKIN_TONES)
    conn.execute(
        "UPDATE users SET mascot_skin_tone = %s WHERE id = %s AND mascot_skin_tone IS NULL",
        (tone, user_id),
    )
    row2 = conn.execute("SELECT mascot_skin_tone FROM users WHERE id = %s", (user_id,)).fetchone()
    return row2["mascot_skin_tone"]


def fetch_unlocked_level(conn, user_id: str) -> int:
    """The highest level whose quest has actually been WON -- 1 (robot) if the user has never won
    one, since Level 1 needs no quest. This, not points_level, is what drives the real mascot/PDF
    theme everywhere in the app."""
    row = conn.execute(
        "SELECT max(level) AS lvl FROM user_level_themes WHERE user_id = %s AND unlocked = true",
        (user_id,),
    ).fetchone()
    return row["lvl"] if row["lvl"] is not None else 1


def win_quest(conn, user_id: str, level: int) -> dict:
    """Records a win for `level`'s quest. Fails closed: rejects an attempt to unlock a level more
    than one past the user's current unlocked_level (no skipping ahead by guessing a higher level
    number in the POST body) and a level with no assigned theme row yet (the user hasn't actually
    reached that point threshold). Idempotent -- winning an already-unlocked level (or any earlier
    one) again is a harmless no-op, never a duplicate/error; this check must come BEFORE the
    next-level-only gate below, since an already-unlocked level is by definition no longer
    "unlocked_level + 1" once it succeeds once."""
    unlocked_level = fetch_unlocked_level(conn, user_id)
    if level <= unlocked_level:
        return {"unlocked": True, "already_unlocked": True}
    if level != unlocked_level + 1:
        return {"unlocked": False, "error": "That quest is not the next one available to you."}

    row = conn.execute(
        "SELECT unlocked FROM user_level_themes WHERE user_id = %s AND level = %s",
        (user_id, level),
    ).fetchone()
    if row is None:
        return {"unlocked": False, "error": "You have not reached that level yet."}
    if row["unlocked"]:
        return {"unlocked": True, "already_unlocked": True}

    conn.execute(
        "UPDATE user_level_themes SET unlocked = true, unlocked_at = now() WHERE user_id = %s AND level = %s",
        (user_id, level),
    )
    return {"unlocked": True, "already_unlocked": False}


def compute_user_level(conn, user_id: str, total_points: int) -> dict:
    """The one function webapp/templating.py's _inject_user calls -- everything a template needs
    to render the right mascot theme (and skin tone), the Ranking page's progress bar, and whether
    a quest is waiting to be played."""
    points_level = level_for_points(total_points)
    unlocked_level = fetch_unlocked_level(conn, user_id)
    theme = "robot" if unlocked_level <= 1 else get_or_assign_theme(conn, user_id, unlocked_level)

    pending_level = None
    pending_theme = None
    if points_level > unlocked_level:
        pending_level = unlocked_level + 1
        pending_theme = get_or_assign_theme(conn, user_id, pending_level)  # assigned eagerly so
        # the quest page knows which character/color to render even before it's won

    return {
        "points_level": points_level,
        "unlocked_level": unlocked_level,
        "theme": theme,
        "pending_level": pending_level,
        "pending_theme": pending_theme,
        "total_points": total_points,
        "level_start_points": threshold_for_level(points_level),  # this points_level's OWN
        # starting threshold, so a progress bar can show movement WITHIN this level, not absolute
        # points against the next threshold (which would understate an early level's progress --
        # Level 2 starting at 150 points already looks like real progress toward Level 3's 400).
        "points_to_next": points_to_next_level(total_points),
        "skin_tone": get_or_assign_skin_tone(conn, user_id),
    }
