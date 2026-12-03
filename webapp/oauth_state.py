"""The OAuth handshake's state token, for every provider sign-in (Slack, Jira, Google, Microsoft,
Salesforce, Teams, Zoom, Webex, Google Meet, calendars, documents, email).

`issue` records who started a sign-in, for which organization or project, and returns the token to
send to the provider. `consume` checks it when the provider sends the person back, and is where every
rule about that check lives:

- a token works once and for ten minutes (deleted as it's read, so a replay finds nothing);
- it must come back to the same person who started it;
- if it was started inside an organization, that person must still belong to it.

A failed check raises HTTPException (400 for a missing, used or expired token, 403 otherwise) with a
plain message and no provider detail. Routes keep only the provider-specific exchange and where to
send the person next. Not a FastAPI dependency (ADR-0001): routes call it directly.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

TTL = timedelta(minutes=10)


@dataclass(frozen=True)
class Grant:
    provider: str
    user_id: str
    org_id: str | None
    project_id: str | None


def issue(conn, provider: str, user_id: str, *, org_id: str | None = None, project_id: str | None = None) -> str:
    token = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO oauth_states (token, provider, org_id, project_id, user_id, expires_at) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (token, provider, org_id, project_id, user_id, datetime.now(timezone.utc) + TTL),
    )
    return token


def consume(conn, token: str | None, providers: str | tuple[str, ...], user_id: str) -> Grant:
    """The sign-in `token` names, if it's unused, unexpired, one of `providers`, started by `user_id`,
    and (when it was started in an organization) `user_id` still belongs there."""
    if not token:
        raise HTTPException(status_code=400, detail="This sign-in link is missing its check. Start connecting again.")
    names = (providers,) if isinstance(providers, str) else tuple(providers)
    row = conn.execute(
        "DELETE FROM oauth_states WHERE token = %s AND provider = ANY(%s) AND expires_at > now() "
        "RETURNING provider, user_id, org_id, project_id",
        (token, list(names)),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=400, detail="This sign-in expired or was already used. Start connecting again.")
    if str(row["user_id"]) != str(user_id):
        raise HTTPException(status_code=403, detail="This sign-in was started by someone else.")
    org_id = str(row["org_id"]) if row["org_id"] else None
    if org_id and not conn.execute(
            "SELECT 1 FROM user_orgs WHERE org_id = %s AND user_id = %s", (org_id, user_id)).fetchone():
        raise HTTPException(status_code=403, detail="You no longer belong to this organization.")
    if org_id and conn.execute("SELECT 1 FROM users WHERE id = %s AND is_operator", (user_id,)).fetchone():
        # Founder and operator privacy boundary (AGENTS.md): operators never connect a team's sources.
        raise HTTPException(status_code=403, detail="Operator accounts can't connect a team's tools. Sign in with your everyday account.")
    return Grant(provider=row["provider"], user_id=str(row["user_id"]), org_id=org_id,
                 project_id=str(row["project_id"]) if row["project_id"] else None)
