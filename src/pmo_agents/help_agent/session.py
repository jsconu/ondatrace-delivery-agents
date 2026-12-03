"""Resumable Help Bot conversation state, backed by help_sessions. Mirrors intake/session.py's
shape (transcript-in-Postgres, load_or_create/persist), minus every charter-specific field --
this session is per-USER (help_sessions.user_id, unique), not per-project.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import psycopg
from psycopg.types.json import Jsonb


@dataclass
class HelpSession:
    id: str
    user_id: str
    transcript: list[dict] = field(default_factory=list)


def _from_row(row: dict) -> HelpSession:
    return HelpSession(id=str(row["id"]), user_id=str(row["user_id"]), transcript=row["transcript"])


def load_or_create(conn: psycopg.Connection, user_id: str) -> HelpSession:
    row = conn.execute("SELECT * FROM help_sessions WHERE user_id = %s", (user_id,)).fetchone()
    if row is not None:
        return _from_row(row)
    row = conn.execute(
        "INSERT INTO help_sessions (user_id) VALUES (%s) RETURNING *", (user_id,)
    ).fetchone()
    return _from_row(row)


def persist(conn: psycopg.Connection, session: HelpSession) -> None:
    conn.execute(
        "UPDATE help_sessions SET transcript = %s WHERE id = %s",
        (Jsonb(session.transcript), session.id),
    )


def fetch_transcript(conn: psycopg.Connection, user_id: str) -> list[dict]:
    """Read-only, never creates a row -- lets the webapp's GET route render an existing
    conversation without writing on a page view (mirrors Intake's own GET-never-writes
    convention). [] for a user who's never sent a message yet."""
    row = conn.execute("SELECT transcript FROM help_sessions WHERE user_id = %s", (user_id,)).fetchone()
    return row["transcript"] if row else []
