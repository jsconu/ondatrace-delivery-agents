"""Pulling one person's own source (their email or calendar) into an organization: the same steps
whether the worker runs it on schedule or the person presses Sync now.

`prepare` decides whether the pull may happen and gets a valid token first:
- the pilot must read this source (pilot_setup.read_allowed);
- the person must still belong to the organization;
- the connection is locked, so a token the provider rotates is saved even if the pull then fails;
- an expired or revoked sign-in becomes a "reconnect" notification for the organization rather than
  an error, and a connection that works again has that notification dismissed.
It returns None to go ahead, or the result that ends the run. `pull_now` is prepare, then the pull.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Kind:
    table: str
    what: str                  # how a reconnect notification names it ("email", "calendar")
    fetch: Callable            # (conn, user_id, connection_id) -> decrypted connection or None
    token: Callable            # (conn, connection, client) -> access token, raising auth_error
    auth_error: type[Exception]
    pull: Callable             # (conn, org_id, user_id, connection_id, client) -> result


def _kinds() -> dict[str, Kind]:
    from pmo_agents.calendar_sync import tools as calendar
    from pmo_agents.calendar_sync.errors import CalendarAuthError
    from pmo_agents.email_sync import tools as email
    from pmo_agents.email_sync.errors import EmailAuthError
    return {
        "email": Kind("user_email_connections", "email", email.fetch_connection, email.get_valid_access_token,
                      EmailAuthError, email.pull_emails_as_signal),
        "calendar": Kind("user_calendar_connections", "calendar", calendar.fetch_connection,
                         calendar.get_valid_access_token, CalendarAuthError, calendar.pull_calendar_events_as_signal),
    }


def refresh_or_reauth(conn, org_id: str, user_id: str, connection_id: str, provider: str, client, *,
                      fetch, token, auth_error, what: str) -> dict | None:
    """Get a valid token now; a revoked sign-in becomes a reconnect notification, not an error."""
    from pmo_agents.notifications.tools import (
        create_connection_reauth_notification, dismiss_connection_reauth_notifications,
    )
    if not conn.execute("SELECT 1 FROM user_orgs WHERE org_id = %s AND user_id = %s FOR KEY SHARE",
                        (org_id, user_id)).fetchone():
        return {"status": "membership_removed"}  # their own sources aren't read for an org they left
    connection = fetch(conn, user_id, connection_id)
    if connection is None:
        return None  # the pull raises its own clear error for a connection that has vanished
    try:
        token(conn, connection, client)
    except auth_error as exc:
        create_connection_reauth_notification(conn, org_id, connection_id, provider, what,
                                              connection.get("provider_account_email"))
        return {"status": "reauth_required", "error": str(exc)}
    dismiss_connection_reauth_notifications(conn, connection_id)
    return None


def prepare(conn, kind: str, org_id: str, user_id: str, connection_id: str, provider: str, client) -> dict | None:
    from pmo_agents import pilot_setup
    k = _kinds()[kind]
    if not pilot_setup.read_allowed(conn, org_id, pilot_setup.personal_type(provider, kind)):
        return pilot_setup.skipped_read()
    conn.execute(f"SELECT id FROM {k.table} WHERE id = %s AND user_id = %s FOR UPDATE", (connection_id, user_id))
    return refresh_or_reauth(conn, org_id, user_id, connection_id, provider, client,
                             fetch=k.fetch, token=k.token, auth_error=k.auth_error, what=k.what)


def pull_now(conn, kind: str, org_id: str, user_id: str, connection_id: str, provider: str, client) -> dict:
    """Prepare, then pull one batch. The prepare step's result (paused, left, reconnect) is returned
    as is, so callers can tell the person what happened."""
    stopped = prepare(conn, kind, org_id, user_id, connection_id, provider, client)
    if stopped is not None:
        return stopped
    return _kinds()[kind].pull(conn, org_id, user_id, connection_id, client)
