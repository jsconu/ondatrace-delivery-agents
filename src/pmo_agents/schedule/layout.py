"""Pure timeline layout math for the native PPM schedule views (Phase 28) -- no DB, no LLM. One
generic function is reused for both the project-level Gantt (rows = tasks, each with one
date-bounded bar, plus milestone rows with a marker) and the portfolio-level rollup (rows =
projects, milestone markers only, no bars), matching this codebase's "all logic in Python,
templates are dumb rendering" convention.
"""

from __future__ import annotations

from datetime import timedelta

CHART_WIDTH = 1000  # SVG viewBox X units, spanning the full computed date range
ROW_HEIGHT = 40  # SVG viewBox Y units per row
_MIN_BAR_WIDTH = CHART_WIDTH * 0.015  # floor so a zero/short-duration bar stays visible/clickable
_GRIDLINE_WEEKLY_THRESHOLD_DAYS = 90  # weekly gridlines below this range, monthly above it


def compute_timeline_layout(rows: list[dict]) -> dict:
    """rows: [{"label": str, "row_data": <opaque, carried through for the template/caller>,
    "bars": [{"start": date|None, "end": date|None, **extra}], "markers": [{"date": date|None, **extra}]}].

    A bar missing one of its two dates degrades to a minimum-width point at whichever date it does
    have, rather than being dropped -- rendered identically to a normal bar (same shape, just
    floor-width), so callers don't need a separate code path for the partial-date case. A row with
    no usable date anywhere (no bar/marker with a real date) is moved to `unscheduled_rows` instead
    of being silently omitted.

    Returns {"has_data": bool, "range_start", "range_end", "positioned_rows": [...],
    "unscheduled_rows": [...]}. positioned_rows entries: {"label", "row_data", "y",
    "bars": [{"x", "width", "y", **extra}], "markers": [{"x", "y", **extra}]}.
    unscheduled_rows entries: {"label", "row_data"}.
    """
    all_dates = []
    scheduled_rows = []
    unscheduled_rows = []

    for row in rows:
        bars = row.get("bars") or []
        markers = row.get("markers") or []
        row_dates = [b["start"] for b in bars if b.get("start")] + [b["end"] for b in bars if b.get("end")]
        row_dates += [m["date"] for m in markers if m.get("date")]
        if row_dates:
            all_dates.extend(row_dates)
            scheduled_rows.append(row)
        else:
            unscheduled_rows.append({"label": row["label"], "row_data": row.get("row_data")})

    if not all_dates:
        return {
            "has_data": False, "range_start": None, "range_end": None,
            "positioned_rows": [], "gridlines": [],
            "unscheduled_rows": unscheduled_rows + [
                {"label": r["label"], "row_data": r.get("row_data")} for r in scheduled_rows
            ],
        }

    range_start = min(all_dates)
    range_end = max(all_dates)
    total_days = (range_end - range_start).days or 1

    def x_for(d) -> float:
        return round((d - range_start).days / total_days * CHART_WIDTH, 2)

    gridlines = _compute_gridlines(range_start, range_end, total_days, x_for)

    positioned_rows = []
    for i, row in enumerate(scheduled_rows):
        y = i * ROW_HEIGHT
        bars = []
        for bar in row.get("bars") or []:
            start, end = bar.get("start"), bar.get("end")
            if start and end:
                x1, x2 = x_for(start), x_for(end)
            elif start:
                x1 = x2 = x_for(start)
            elif end:
                x1 = x2 = x_for(end)
            else:
                continue
            width = max(x2 - x1, _MIN_BAR_WIDTH)
            extra = {k: v for k, v in bar.items() if k not in ("start", "end")}
            bars.append({"x": x1, "width": width, "y": y, **extra})
        markers = []
        for marker in row.get("markers") or []:
            d = marker.get("date")
            if not d:
                continue
            extra = {k: v for k, v in marker.items() if k != "date"}
            markers.append({"x": x_for(d), "y": y, **extra})
        positioned_rows.append(
            {"label": row["label"], "row_data": row.get("row_data"), "y": y, "bars": bars, "markers": markers}
        )

    return {
        "has_data": True, "range_start": range_start, "range_end": range_end,
        "positioned_rows": positioned_rows, "gridlines": gridlines,
        "unscheduled_rows": unscheduled_rows,
    }


def _compute_gridlines(range_start, range_end, total_days: int, x_for) -> list[dict]:
    """Evenly-spaced vertical date markers -- weekly for a range under ~3 months, monthly beyond
    that, so a long-running project's chart doesn't get cluttered with a gridline every 7 days.
    Without this, nothing inside the chart itself shows where a given week/month (or "today")
    falls -- only an out-of-band caption above it gives the overall date range."""
    step = timedelta(days=7 if total_days <= _GRIDLINE_WEEKLY_THRESHOLD_DAYS else 30)
    gridlines = []
    d = range_start
    while d <= range_end:
        gridlines.append({"x": x_for(d), "label": d.strftime("%b %d")})
        d += step
    return gridlines


def compute_dependency_edges(dependencies: list[dict], positioned_rows: list[dict]) -> list[dict]:
    """Resolves task_dependencies edges to SVG line coordinates, using each positioned row's own
    first bar (a task row has exactly one). dependencies: [{"task_id", "depends_on_task_id"}].
    positioned_rows: from compute_timeline_layout -- each row's row_data must carry an "id" key
    matching a task id for this to resolve. An edge referencing a task that isn't in
    positioned_rows (unscheduled, or not a task row at all) is omitted, not an error. Only
    meaningful for the project-level Gantt (tasks) -- never called for the portfolio rollup.
    """
    coords_by_task_id: dict[str, dict] = {}
    for row in positioned_rows:
        row_data = row.get("row_data") or {}
        task_id = row_data.get("id")
        if task_id is None or not row["bars"]:
            continue
        bar = row["bars"][0]
        coords_by_task_id[str(task_id)] = {
            "start_x": bar["x"], "end_x": bar["x"] + bar["width"], "y": row["y"] + ROW_HEIGHT / 2,
        }

    edges = []
    for dep in dependencies:
        pred = coords_by_task_id.get(str(dep["depends_on_task_id"]))
        succ = coords_by_task_id.get(str(dep["task_id"]))
        if pred is None or succ is None:
            continue
        edges.append({"x1": pred["end_x"], "y1": pred["y"], "x2": succ["start_x"], "y2": succ["y"]})
    return edges
