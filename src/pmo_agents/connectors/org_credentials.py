"""Renewing the sign-in of a source connected for an organization (Jira, Salesforce, Teams channels),
stored encrypted on its org_connectors row(s). The one place their token lifecycle lives.

`renew` locks the rows, re-reads them and only then decides: two syncs that both saw an expiring token
take turns, and the second one uses what the first saved instead of spending the refresh token again
(Atlassian and Microsoft replace the refresh token every time). Several rows can share one sign-in
(one Atlassian sign-in covering several Jira sites); they're renewed and saved together, since renewing
one voids the others' refresh token.

Callers decide where the renewal is committed. It must not be rolled back with a failed read that
follows it, or the provider's new refresh token is lost: Jira renews on its own connection, and a
signal import renews in its own transaction before the import starts (signal_sync).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from psycopg.types.json import Jsonb

from pmo_agents.encryption import decrypt_credentials_dict, encrypt_credentials_dict


def expiring(credentials: dict, margin: timedelta, now: datetime | None = None) -> bool:
    """Whether a signed-in token has less than `margin` left. Unknown expiry counts as expiring."""
    try:
        expires_at = datetime.fromisoformat(str(credentials.get("expires_at") or ""))
    except ValueError:
        return True
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at - (now or datetime.now(timezone.utc)) < margin


def renew(conn, org_id: str, connector_id: str, refresh: Callable[[dict], dict], *,
          needed: Callable[[dict], bool], shared_by: str | None = None) -> dict:
    """The current credentials of `connector_id`, renewed first when `needed(credentials)` still holds
    once the rows are locked. `refresh(credentials) -> new token fields` calls the provider; the new
    fields are merged into every row's credentials. `shared_by`: a config key whose value marks rows of
    the same sign-in (e.g. "sign_in_id"), renewed together."""
    group = ("OR (config->>%(key)s IS NOT NULL AND config->>%(key)s = "
             "(SELECT config->>%(key)s FROM org_connectors WHERE id = %(id)s AND org_id = %(org)s))") if shared_by else ""
    rows = conn.execute(
        f"SELECT id, credentials FROM org_connectors WHERE org_id = %(org)s AND (id = %(id)s {group}) "
        "ORDER BY id FOR UPDATE",
        {"org": org_id, "id": connector_id, "key": shared_by},
    ).fetchall()
    sharing = {str(r["id"]): decrypt_credentials_dict(r["credentials"] or {}) for r in rows}
    if str(connector_id) not in sharing:
        raise LookupError("That connection no longer exists.")
    current = sharing[str(connector_id)]
    if not needed(current):  # already fine, or renewed by another sync while this one waited
        return current
    tokens = refresh(current)
    for row_id, creds in sharing.items():
        conn.execute("UPDATE org_connectors SET credentials = %s, updated_at = now() WHERE id = %s",
                     (Jsonb(encrypt_credentials_dict({**creds, **tokens})), row_id))
    return {**current, **tokens}
