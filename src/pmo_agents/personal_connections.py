"""A person's own connection to a provider (email, calendar, documents, meeting platform): storing it,
and handing out a valid access token. The one place the token lifecycle lives.

Each kind of connection is a `Store` (an adapter: its table, its auth error, what to reset when the
person signs in as a different account). The rules every store shares:

- Tokens are encrypted at rest (pmo_agents.encryption); rows stored before encryption still read.
- Reconnecting keeps the refresh token on file when the provider doesn't send a new one.
- Signing in as a different account (or an unknown one) runs the store's `on_account_change`, since
  unfinished paging belongs to the old account. Unknown identity is never taken as the same account.
- A token is refreshed under a row lock, re-read first: two jobs refreshing the same connection at
  once (a calendar pull and a Teams transcript sync share a Microsoft row) can't both spend a refresh
  token the provider rotates. Whichever refreshes second uses the first one's result.
- A provider that rotates refresh tokens has the new one kept; otherwise the old one stays.
- Any failure to get a token raises the store's auth error, never a raw provider exception, so
  callers can say "reconnect".
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from cryptography.fernet import InvalidToken
from psycopg.types.json import Jsonb

from pmo_agents.encryption import decrypt_text, encrypt_text

EXPIRY_BUFFER = timedelta(seconds=60)  # refresh a little early so a token can't expire mid-call


@dataclass(frozen=True)
class Store:
    table: str
    auth_error: type[Exception]
    # Run after a reconnect as a different (or unknown) account, with the connection id.
    on_account_change: Callable[[object, str], None] | None = None
    # Columns set only when the connection is first created (e.g. default mail to skip).
    insert_defaults: dict = field(default_factory=dict)


def expires_at(token_data: dict) -> datetime | None:
    seconds = token_data.get("expires_in")
    return datetime.now(timezone.utc) + timedelta(seconds=int(seconds)) if seconds is not None else None


def decrypt(value: str | None) -> str | None:
    """A stored token in plain text. A row from before encryption (InvalidToken) reads as stored; a
    missing ENCRYPTION_KEY still raises."""
    if value is None:
        return None
    try:
        return decrypt_text(value)
    except InvalidToken:
        return value


def decrypt_row(row: dict) -> dict:
    row["access_token"] = decrypt(row.get("access_token"))
    row["refresh_token"] = decrypt(row.get("refresh_token"))
    return row


def _same_account(before: str | None, after: str | None) -> bool:
    return before is not None and after is not None and before.strip().casefold() == after.strip().casefold()


def save(conn, store: Store, user_id: str, provider: str, token_data: dict, account_email: str | None,
         *, columns: dict | None = None) -> str:
    """Store (or replace) this person's connection to `provider`; returns its id. `columns`: the
    store's own columns to set every time (e.g. calendar's transcripts_enabled)."""
    columns = dict(columns or {})
    existing = conn.execute(f"SELECT id, provider_account_email FROM {store.table} WHERE user_id = %s AND provider = %s",
                            (user_id, provider)).fetchone()
    refresh = token_data.get("refresh_token")
    values = {"user_id": user_id, "provider": provider, "access_token": encrypt_text(token_data["access_token"]),
              "refresh_token": encrypt_text(refresh) if refresh else None, "token_expires_at": expires_at(token_data),
              "provider_account_email": account_email, **columns,
              **{k: (Jsonb(v) if isinstance(v, (list, dict)) else v) for k, v in store.insert_defaults.items()}}
    names = list(values)
    updates = ["access_token = EXCLUDED.access_token",
               f"refresh_token = COALESCE(EXCLUDED.refresh_token, {store.table}.refresh_token)",
               "token_expires_at = EXCLUDED.token_expires_at",
               "provider_account_email = EXCLUDED.provider_account_email"] + [f"{c} = EXCLUDED.{c}" for c in columns]
    row = conn.execute(
        f"INSERT INTO {store.table} ({', '.join(names)}) VALUES ({', '.join(['%s'] * len(names))}) "
        f"ON CONFLICT (user_id, provider) DO UPDATE SET {', '.join(updates)} RETURNING id",
        [values[n] for n in names]).fetchone()
    connection_id = str(row["id"])
    if existing is not None and not _same_account(existing["provider_account_email"], account_email):
        if store.on_account_change:
            store.on_account_change(conn, connection_id)
    return connection_id


def valid_access_token(conn, store: Store, connection: dict, refresh: Callable[[str], dict]) -> str:
    """A usable access token for `connection` (a decrypted row; updated in place), refreshing it with
    `refresh(refresh_token) -> token data` when it's about to expire."""
    def fresh(when) -> bool:
        return when is not None and when - EXPIRY_BUFFER > datetime.now(timezone.utc)

    if fresh(connection.get("token_expires_at")):
        return connection["access_token"]
    current = conn.execute(f"SELECT access_token, refresh_token, token_expires_at FROM {store.table} "
                           "WHERE id = %s FOR UPDATE", (connection["id"],)).fetchone()
    if current is None:
        raise store.auth_error("This connection was removed. Connect it again.")
    current = decrypt_row(dict(current))
    connection.update(current)
    if fresh(current["token_expires_at"]):  # another job refreshed it while this one waited
        return current["access_token"]
    if not current["refresh_token"]:
        raise store.auth_error("This connection has expired. Connect it again.")
    try:
        data = refresh(current["refresh_token"])
    except store.auth_error:
        raise
    except Exception as exc:
        raise store.auth_error("The provider wouldn't renew this connection. Connect it again.") from exc
    access = data.get("access_token")
    if not access:
        raise store.auth_error("The provider wouldn't renew this connection. Connect it again.")
    rotated = data.get("refresh_token") or current["refresh_token"]
    when = expires_at(data)
    conn.execute(f"UPDATE {store.table} SET access_token = %s, refresh_token = %s, token_expires_at = %s WHERE id = %s",
                 (encrypt_text(access), encrypt_text(rotated), when, connection["id"]))
    connection.update(access_token=access, refresh_token=rotated, token_expires_at=when)
    return access
