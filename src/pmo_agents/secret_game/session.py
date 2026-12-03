"""Per-user secret-game session persistence -- one row per user, loaded lazily and updated in
place, mirroring help_agent/session.py's shape (minus any LLM involvement, since this is a pure
deterministic engine, not a conversation).

load_or_create itself never resets anything -- a plain page reload right after winning still shows
the "*** YOU HAVE WON ***" room and transcript intact. reset_for_new_playthrough is called
separately, only from the POST route, and only when the player tries to act again after already
having won: that's what makes the NEXT playthrough a freshly re-randomized room-map variant (per
the user's own request that replaying feels different each time) without yanking the win screen
out from under someone who just reloaded the page to admire it.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from psycopg.types.json import Jsonb

from pmo_agents.secret_game.engine import new_game_state

_MAX_TRANSCRIPT = 30


@dataclass
class SecretGameSession:
    id: str
    user_id: str
    state: dict = field(default_factory=new_game_state)
    transcript: list[dict] = field(default_factory=list)


def load_or_create(conn, user_id: str) -> SecretGameSession:
    row = conn.execute(
        "SELECT id, user_id, state, transcript FROM secret_game_sessions WHERE user_id = %s",
        (user_id,),
    ).fetchone()
    if row is not None:
        return SecretGameSession(**row)

    row = conn.execute(
        "INSERT INTO secret_game_sessions (user_id, state) VALUES (%s, %s) "
        "RETURNING id, user_id, state, transcript",
        (user_id, Jsonb(new_game_state())),
    ).fetchone()
    return SecretGameSession(**row)


def reset_for_new_playthrough(session: SecretGameSession) -> None:
    """Mutates `session` in place -- picks a fresh random room-map variant and clears progress/
    transcript. Callers persist() afterward like any other state change."""
    session.state = new_game_state()
    session.transcript = []


def persist(conn, session: SecretGameSession) -> None:
    truncated = session.transcript[-_MAX_TRANSCRIPT:]
    conn.execute(
        "UPDATE secret_game_sessions SET state = %s, transcript = %s WHERE id = %s",
        (Jsonb(session.state), Jsonb(truncated), session.id),
    )
    session.transcript = truncated
