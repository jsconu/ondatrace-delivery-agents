"""Pure layout math for the header's per-project skyline -- one small building per active
(finalized) project in the org, colored by that project's own real Status Agent classification.
Mirrors schedule/layout.py's own role: all positioning/sizing computed here in plain Python, so
base.html's template only has to loop and render, never do arithmetic (this app's own established
"logic in Python, templates stay dumb" convention).

Deliberately status-color-driven, not per-mascot-theme like the points-driven garden build --
using both color systems on the same object at once (real project health AND an unrelated
gamification theme) would read as two competing meanings for the same color, so this superseded
the tower's earlier per-theme styling rather than combining with it.
"""

from __future__ import annotations

import hashlib

# The same "text" (higher-contrast) badge colors already used for status pills elsewhere in this
# app (webapp/static/style.css's .badge-on_track etc.) -- reused verbatim rather than inventing a
# second palette, and legible as small solid shapes where the pale .badge *background* colors
# would wash out at this size.
STATUS_COLORS = {
    "on_track": "#065f46",
    "at_risk": "#92400e",
    "off_track": "#991b1b",
    "insufficient_data": "#374151",
}
_NO_STATUS_COLOR = "#9ca3af"  # a project with no status_reports row yet -- genuinely distinct
# from insufficient_data (which means a real scan ran and found too little signal); this means no
# scan has ever run for this project at all.

STATUS_LABELS = {
    "on_track": "On track",
    "at_risk": "At risk",
    "off_track": "Off track",
    "insufficient_data": "Insufficient data",
}
_NO_STATUS_LABEL = "No status yet"

_MIN_HEIGHT = 10
_MAX_HEIGHT = 34  # leaves room below GROUND_Y for the ground line itself, and above y=0 for headroom
_GAP = 2

# Exposed on the returned dict (as viewbox_height/ground_y) so base.html never hardcodes these --
# a design-review finding: the template previously repeated 37/40 as raw literals in three places,
# with nothing tying them back to _MAX_HEIGHT here, so tuning this module's own drawing area would
# have silently drifted out of sync with the template's independent copies.
VIEWBOX_HEIGHT = 40
GROUND_Y = 37


def _deterministic_height(project_id: str) -> int:
    """A stable, per-project pseudo-random height so the skyline has real visual variety without
    encoding anything numerically meaningful (there's no single "how tall should a project be"
    metric) -- and, being a pure hash of the id, it never jitters between page loads or reshuffles
    when an unrelated project's status changes."""
    digest = hashlib.sha256(project_id.encode("utf-8")).hexdigest()
    span = _MAX_HEIGHT - _MIN_HEIGHT
    return _MIN_HEIGHT + (int(digest, 16) % (span + 1))


def _windows(building_x: float, building_y: float, width: float, height: float) -> list[dict]:
    """A small grid of window squares -- one row per ~9px of height, two columns when the
    building is wide enough for them not to crowd together, otherwise one centered column. Purely
    decorative (what makes this read as "a little building" rather than a bare colored bar), so
    coordinates are deliberately simple, not trying to model real floors. Returns ABSOLUTE x/y
    (already offset by the building's own position and centered on the 2px window square) so the
    template can draw each one with zero arithmetic of its own -- just read x/y directly."""
    row_count = max(1, int(height // 9))
    two_columns = width >= 14
    columns = [width * 0.3, width * 0.7] if two_columns else [width * 0.5]
    windows = []
    for row in range(row_count):
        rel_y = 3 + row * 7
        if rel_y > height - 4:
            break
        for rel_x in columns:
            windows.append({
                "x": round(building_x + rel_x - 1, 1),
                "y": round(building_y + rel_y, 1),
            })
    return windows


def compute_header_skyline(
    projects: list[dict], max_total_width: int = 320, min_building_width: int = 10,
    max_building_width: int = 26,
) -> dict:
    """projects: [{"id", "name", "status"}, ...] -- status is an overall_status string or None
    (never scanned yet). Returns {"buildings": [...], "total_width": float, "viewbox_height": int,
    "ground_y": int} where each building carries EVERY coordinate the template needs, already
    absolute: id, name, x, y, width, height, color, status_label, windows (each already absolute
    x/y too) -- the template only loops and renders, it never computes a position itself. Building
    width shrinks as the project count grows so the whole skyline fits within max_total_width --
    this is the actual "fill the available header space" mechanic: an org with 3 projects gets 3
    wide buildings, an org with 20 gets 20 narrow ones, both filling roughly the same total width
    rather than the strip growing unboundedly. Callers are expected to have already capped
    `projects` to a sane count (e.g. via a DB LIMIT) -- this function does not enforce one itself,
    since deciding what counts as "too many to show" is a caller concern (the overflow-count
    messaging lives in the caller, not here)."""
    if not projects:
        return {"buildings": [], "total_width": 0.0, "viewbox_height": VIEWBOX_HEIGHT, "ground_y": GROUND_Y}

    count = len(projects)
    ideal_width = (max_total_width - _GAP * (count - 1)) / count
    width = max(min_building_width, min(max_building_width, ideal_width))

    buildings = []
    x = 0.0
    for project in projects:
        status = project.get("status")
        color = STATUS_COLORS.get(status, _NO_STATUS_COLOR)
        label = STATUS_LABELS.get(status, _NO_STATUS_LABEL)
        height = _deterministic_height(project["id"])
        y = GROUND_Y - height
        buildings.append({
            "id": project["id"],
            "name": project["name"],
            "x": round(x, 1),
            "y": round(y, 1),
            "width": round(width, 1),
            "height": height,
            "color": color,
            "status_label": label,
            "windows": _windows(x, y, width, height),
        })
        x += width + _GAP

    return {
        "buildings": buildings,
        "total_width": round(x - _GAP, 1),
        "viewbox_height": VIEWBOX_HEIGHT,
        "ground_y": GROUND_Y,
    }
