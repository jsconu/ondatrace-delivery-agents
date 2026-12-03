"""Data access + save functions for the closing retrospective (Phase 34, PM-interview-calibrated:
"the one thing worth capturing at close: what you'd tell a brand-new PM inheriting a similar
project"). Mirrors digest/tools.py's shape almost exactly -- one save tool, a deterministic
fallback save guaranteeing exactly one row per run regardless of model behavior.
"""

from __future__ import annotations

from psycopg.types.json import Jsonb

from pmo_agents import memory

TOOL_DEFINITIONS = [
    {
        "name": "save_retrospective",
        "description": "Save this project's closing retrospective. Call exactly once, when done.",
        "input_schema": {
            "type": "object",
            "properties": {
                "overview": {"type": "string"},
                "lessons_learned": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["overview", "lessons_learned"],
        },
    },
]


def fetch_project_for_retrospective(conn, org_id: str, project_id: str) -> dict | None:
    row = conn.execute(
        "SELECT id, project_name, status FROM projects WHERE id = %s AND org_id = %s",
        (project_id, org_id),
    ).fetchone()
    return dict(row) if row else None


def save_retrospective(conn, ctx, overview: str, lessons_learned: list[str]) -> dict:
    if ctx.saved:
        return {"error": "retrospective already saved this run"}
    row = conn.execute(
        "INSERT INTO project_retrospectives (project_id, org_id, overview, lessons_learned) "
        "VALUES (%s, %s, %s, %s) RETURNING id",
        (ctx.project_id, ctx.org_id, overview, Jsonb(lessons_learned)),
    ).fetchone()
    ctx.saved = True
    ctx.retrospective_id = str(row["id"])
    # Each lesson also becomes a *proposed* org-wide memory (pmo_agents/memory.py) -- org-wide, not
    # scoped to this now-closed project, since the whole point is carrying it into the next one.
    # Proposed, not active: nothing a model wrote reaches a future prompt until an Owner approves it.
    for lesson in lessons_learned:
        if lesson.strip() and len(lesson) <= memory.MAX_CONTENT_LENGTH:
            memory.remember(
                conn, ctx.org_id, kind="lesson", content=lesson, source="retrospective",
                source_ref=ctx.retrospective_id,
            )
    return {"saved": True, "retrospective_id": ctx.retrospective_id}


def save_fallback_retrospective(conn, ctx) -> dict:
    """Deterministic, model-independent -- mirrors save_fallback_draft's own honest "synthesis
    unavailable" wording rather than fabricating lessons with no real judgment behind them. An
    empty lessons_learned list beats invented platitudes."""
    return save_retrospective(conn, ctx, "Retrospective narrative unavailable this run.", [])


def fetch_latest_retrospective(conn, project_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM project_retrospectives WHERE project_id = %s ORDER BY created_at DESC LIMIT 1",
        (project_id,),
    ).fetchone()
    return dict(row) if row else None


def dispatch_tool_call(conn, ctx, tool_name: str, tool_input: dict) -> dict:
    if tool_name == "save_retrospective":
        return save_retrospective(conn, ctx, tool_input["overview"], tool_input["lessons_learned"])
    raise ValueError(f"unknown tool: {tool_name}")
