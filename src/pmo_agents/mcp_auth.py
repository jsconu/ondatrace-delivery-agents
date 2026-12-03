"""Per-person sign-in for the Ondatrace MCP server over HTTPS.

MCP clients (Claude, Copilot and others) connect with standard OAuth 2.1: the assistant registers
itself, sends the person to Ondatrace to approve it, and receives tokens that act as that person in
one organization. The MCP library supplies the protocol endpoints (/authorize, /token, /register,
/revoke and the metadata documents) and checks PKCE, redirect addresses and code expiry; this module
is the storage behind them and the approval itself.

- Approval happens on an Ondatrace page (webapp/routes/mcp_sign_in.py) while the person is signed in,
  with two-step sign-in if they use it. They choose the organization and whether the assistant may
  only read or may also suggest (add signals, ratings, proposed changes, reviews). Nothing an
  assistant can do approves or changes a project (mcp_server.py).
- What they approve is a grant: one assistant, one person, one organization. Revoking it on the
  Connected assistants page ends every token issued under it.
- Codes and tokens are random, stored only as SHA-256 hashes. Access tokens last an hour; refresh
  tokens last 30 days and are replaced on each use. Presenting a refresh token a second time means
  it was copied, so the whole grant is revoked.
- Every request re-checks that the person still belongs to the organization, so removing a member
  cuts their assistant off at once.
- Assistants may only send people back to https addresses, or http on the person's own computer.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import unicodedata
from contextlib import AbstractContextManager
from datetime import datetime, timedelta, timezone
from typing import Callable
from urllib.parse import urlsplit

import anyio
from pydantic import AnyHttpUrl, ValidationError
from mcp.server.auth.provider import (
    AccessToken, AuthorizationCode, AuthorizationParams, AuthorizeError, RefreshToken, RegistrationError,
    TokenError, construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from pmo_agents import mcp_rollout

SCOPES = ("read", "suggest", "decide")
SCOPE_LABELS = {
    "read": "Read what you can see in Ondatrace: Today, the evidence behind it, projects and their status",
    "suggest": "Set up your project on a free account, add updates, rate items, propose changes for you to approve on Today, schedule reviews, and assign a date check to an Ondatrace member who can read the finding",
    "decide": "Approve a project change, save a forecast you manage, send a follow-up message, or schedule a meeting using the buttons in the Ondatrace card",
}
REQUEST_TTL = timedelta(minutes=10)
CODE_TTL = timedelta(minutes=5)
ACCESS_TTL = timedelta(hours=1)
REFRESH_TTL = timedelta(days=30)
LAST_USED_EVERY = timedelta(minutes=5)
MAX_REDIRECT_URIS = 5
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1"}


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def allowed_redirect(uri: str) -> bool:
    """https anywhere, or http back to the person's own computer (desktop assistants)."""
    parts = urlsplit(str(uri))
    if parts.username or parts.password or parts.fragment:
        return False
    if parts.scheme == "https" and parts.hostname:
        return True
    return parts.scheme == "http" and (parts.hostname or "") in _LOCAL_HOSTS


# Characters that don't print but change how the text around them reads: control characters (line breaks), format
# characters (bidirectional overrides such as U+202E, zero-width joiners) and line/paragraph separators. In a client
# name they could reverse or push aside the redirect host printed next to it on the approval page.
_HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})
UNNAMED_CLIENT = "An AI assistant"


def _has_hidden_characters(text: str) -> bool:
    return any(unicodedata.category(ch) in _HIDDEN_CATEGORIES for ch in text)


def display_client_name(name: str | None) -> str:
    """A self-chosen client name as it may be shown to a person: hidden characters removed, at most 100 characters.
    Registration refuses such names; this also covers clients registered before it did."""
    shown = "".join(ch for ch in (name or "") if unicodedata.category(ch) not in _HIDDEN_CATEGORIES).strip()
    return shown[:100] or UNNAMED_CLIENT


def resource_matches(resource: str | None, expected: str) -> bool:
    """One canonical MCP audience, allowing URL normalization and one trailing slash only."""
    if not isinstance(resource, str) or any(char.isspace() or ord(char) < 32 for char in resource):
        return False
    try:
        candidate = AnyHttpUrl(resource or "")
        target = AnyHttpUrl(expected)
    except (ValidationError, ValueError, TypeError):
        return False
    if candidate.username or candidate.password or candidate.query is not None or candidate.fragment is not None:
        return False
    return str(candidate).removesuffix("/") == str(target).removesuffix("/")


def _token_scopes(row: dict) -> list[str] | None:
    """Never restore missing token scope from a more powerful grant."""
    granted = row["scopes"]
    scopes = row["params"].get("scopes")
    if not isinstance(scopes, list) or not isinstance(granted, list) or "read" not in scopes:
        return None
    if any(s not in SCOPES or s not in granted for s in scopes):
        return None
    return scopes


class AccessGrantToken(AccessToken):
    grant_id: str


class GrantRefreshToken(RefreshToken):
    grant_id: str


class GrantAuthorizationCode(AuthorizationCode):
    grant_id: str


# --- Storage (synchronous; the async provider runs these in a worker thread) ----------------------

def _client(conn, client_id: str) -> OAuthClientInformationFull | None:
    row = conn.execute("SELECT client_info FROM mcp_clients WHERE client_id = %s", (client_id,)).fetchone()
    return OAuthClientInformationFull.model_validate(row["client_info"]) if row else None


def _register(conn, info: OAuthClientInformationFull) -> None:
    uris = [str(u) for u in (info.redirect_uris or [])]
    if not uris or len(uris) > MAX_REDIRECT_URIS or not all(allowed_redirect(u) for u in uris):
        raise RegistrationError("invalid_redirect_uri",
                                "Redirect addresses must be https, or http on localhost, and at most five.")
    if info.client_name and len(info.client_name) > 100:
        raise RegistrationError("invalid_client_metadata", "client_name is too long")
    if info.client_name and _has_hidden_characters(info.client_name):
        raise RegistrationError("invalid_client_metadata", "client_name may not contain line breaks or hidden characters")
    conn.execute("INSERT INTO mcp_clients (client_id, client_info) VALUES (%s, %s::jsonb)",
                 (info.client_id, json.dumps(info.model_dump(mode="json", exclude_none=True))))


def _cached_cimd(conn, client_id: str):
    from pmo_agents.mcp_cimd import CimdClientInfo
    row = conn.execute("SELECT client_info FROM mcp_clients WHERE client_id = %s", (client_id,)).fetchone()
    if row and row["client_info"].get("cimd_cache_until", 0) > _now().timestamp():
        return CimdClientInfo.model_validate(row["client_info"])
    return None


def _store_cimd(conn, info, ttl):
    data = info.model_dump(mode="json", exclude_none=True)
    data["cimd_cache_until"] = _now().timestamp() + ttl
    # The same public identity row supports consent, grants and audit history. Expired metadata
    # remains for those references; it must never be used as a successful discovery cache hit.
    conn.execute("INSERT INTO mcp_clients (client_id, client_info) VALUES (%s, %s::jsonb) "
                 "ON CONFLICT (client_id) DO UPDATE SET client_info = EXCLUDED.client_info",
                 (info.client_id, json.dumps(data)))


def _start_request(conn, client_id: str, params: AuthorizationParams, cimd_redirect: str | None = None) -> str:
    request_id = secrets.token_urlsafe(24)
    stored = params.model_dump(mode="json")
    if cimd_redirect is not None:
        stored["cimd_redirect_uri"] = cimd_redirect
    conn.execute(
        "INSERT INTO mcp_auth_requests (id, client_id, params, expires_at) VALUES (%s, %s, %s::jsonb, %s)",
        (request_id, client_id, json.dumps(stored), _now() + REQUEST_TTL),
    )
    return request_id


def pending_request(conn, request_id: str) -> dict | None:
    """A sign-in waiting for the person's answer: {client_name, redirect_host, params}, or None when
    it doesn't exist or has expired."""
    row = conn.execute(
        "SELECT r.params, c.client_info FROM mcp_auth_requests r JOIN mcp_clients c ON c.client_id = r.client_id "
        "WHERE r.id = %s AND r.expires_at > now()",
        (request_id,),
    ).fetchone()
    if row is None:
        return None
    info = row["client_info"]
    params = row["params"]
    return {
        "client_name": display_client_name(info.get("client_name")),
        "metadata_host": urlsplit(info["client_id"]).hostname if info.get("cimd_redirect_uris") else None,
        "redirect_host": urlsplit(params["redirect_uri"]).hostname or "",
        # Claude registers and asks for "read" only, so what is offered cannot follow what the client asked for: the
        # person chooses on the approval page, read-first (Suggest and Decide start unticked), and the grant holds
        # exactly what they ticked. The token response states the scope that was granted.
        "requested_scopes": list(SCOPES),
        "params": params,
    }


def _take_request(conn, request_id: str) -> tuple[str, dict] | None:
    row = conn.execute(
        "DELETE FROM mcp_auth_requests WHERE id = %s AND expires_at > now() RETURNING client_id, params",
        (request_id,),
    ).fetchone()
    return (row["client_id"], row["params"]) if row else None


def _is_operator(conn, user_id: str) -> bool:
    """Operator accounts never act inside a team's workspace (AGENTS.md privacy boundary)."""
    row = conn.execute("SELECT is_operator FROM users WHERE id = %s", (user_id,)).fetchone()
    return bool(row and row["is_operator"])


def approve(conn, request_id: str, user_id: str, org_id: str, scopes: list[str]) -> str | None:
    """Record the person's approval and return the address to send them back to, carrying a one-time
    code. None when the request has expired or was already answered."""
    if not conn.execute("SELECT 1 FROM user_orgs WHERE user_id = %s AND org_id = %s", (user_id, org_id)).fetchone():
        raise ValueError("You're not a member of that organization.")
    if _is_operator(conn, user_id):
        raise ValueError("Operator accounts can't connect an assistant to a team. Sign in with your everyday account.")
    if not mcp_rollout.org_allowed(conn, org_id, user_id):
        raise ValueError("Assistants aren't enabled for your team yet.")
    scopes = mcp_rollout.permitted_scopes(conn, org_id, [s for s in SCOPES if s in scopes], user_id)
    if "read" not in scopes:
        raise ValueError("An assistant needs at least read access.")
    taken = _take_request(conn, request_id)
    if taken is None:
        return None
    client_id, params = taken
    grant_id = str(conn.execute(
        "INSERT INTO mcp_grants (client_id, user_id, org_id, scopes) VALUES (%s, %s, %s, %s) RETURNING id",
        (client_id, user_id, org_id, scopes),
    ).fetchone()["id"])
    code = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO mcp_tokens (token_hash, grant_id, kind, params, expires_at) VALUES (%s, %s, 'code', %s::jsonb, %s)",
        (_hash(code), grant_id, json.dumps(params), _now() + CODE_TTL),
    )
    return construct_redirect_uri(params["redirect_uri"], code=code, state=params.get("state"))


def deny(conn, request_id: str) -> str | None:
    taken = _take_request(conn, request_id)
    if taken is None:
        return None
    params = taken[1]
    return construct_redirect_uri(params["redirect_uri"], error="access_denied",
                                  error_description="The person declined", state=params.get("state"))


def _live_token(conn, token: str, kind: str) -> dict | None:
    """A token of this kind that hasn't expired or been used, under a grant that is still in force and
    whose person still belongs to the organization, and whose organization (and person) is currently
    enabled for assistants (mcp_rollout.py)."""
    row = conn.execute(
        "SELECT t.token_hash, t.params, t.expires_at, g.id AS grant_id, g.client_id, g.user_id, g.org_id, "
        "g.scopes, g.last_used_at FROM mcp_tokens t JOIN mcp_grants g ON g.id = t.grant_id "
        "JOIN user_orgs uo ON uo.user_id = g.user_id AND uo.org_id = g.org_id "
        "JOIN users u ON u.id = g.user_id AND NOT u.is_operator "
        "WHERE t.token_hash = %s AND t.kind = %s AND t.used_at IS NULL AND t.expires_at > now() "
        "AND g.revoked_at IS NULL",
        (_hash(token), kind),
    ).fetchone()
    if row is not None and not mcp_rollout.org_allowed(conn, str(row["org_id"]), str(row["user_id"])):
        return None
    return row


def _issue(conn, grant_id: str, scopes: list[str], resource: str | None) -> OAuthToken:
    access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    params = json.dumps({"scopes": scopes, "resource": resource})
    conn.execute(
        "INSERT INTO mcp_tokens (token_hash, grant_id, kind, params, expires_at) VALUES "
        "(%s, %s, 'access', %s::jsonb, %s), (%s, %s, 'refresh', %s::jsonb, %s)",
        (_hash(access), grant_id, params, _now() + ACCESS_TTL, _hash(refresh), grant_id, params, _now() + REFRESH_TTL),
    )
    return OAuthToken(access_token=access, token_type="Bearer", expires_in=int(ACCESS_TTL.total_seconds()),
                      refresh_token=refresh, scope=" ".join(scopes))


def _use(conn, token: str, kind: str) -> bool:
    """Mark a one-time code or refresh token used; False when someone used it first."""
    return conn.execute(
        "UPDATE mcp_tokens SET used_at = now() WHERE token_hash = %s AND kind = %s AND used_at IS NULL RETURNING 1",
        (_hash(token), kind),
    ).fetchone() is not None


def revoke_grant(conn, grant_id: str, user_id: str | None = None) -> bool:
    """End a grant and every token under it. With user_id, only that person's own grant."""
    sql = "UPDATE mcp_grants SET revoked_at = now() WHERE id = %s AND revoked_at IS NULL"
    args: tuple = (grant_id,)
    if user_id is not None:
        sql += " AND user_id = %s"
        args += (user_id,)
    if conn.execute(sql + " RETURNING 1", args).fetchone() is None:
        return False
    conn.execute("DELETE FROM mcp_tokens WHERE grant_id = %s", (grant_id,))
    return True


def list_grants(conn, user_id: str) -> list[dict]:
    """A person's assistants that are still connected, newest first."""
    rows = conn.execute(
        "SELECT g.id, g.org_id, g.scopes, g.created_at, g.last_used_at, o.name AS org_name, c.client_info->>'client_name' AS client_name "
        "FROM mcp_grants g JOIN orgs o ON o.id = g.org_id JOIN mcp_clients c ON c.client_id = g.client_id "
        "WHERE g.user_id = %s AND g.revoked_at IS NULL ORDER BY g.created_at DESC",
        (user_id,),
    ).fetchall()
    return [{**dict(r), "id": str(r["id"]), "org_id": str(r["org_id"]), "client_name": display_client_name(r["client_name"])} for r in rows]


# --- The provider the MCP library calls ----------------------------------------------------------

class OndatraceOAuthProvider:
    """OAuthAuthorizationServerProvider backed by Postgres. `connect()` returns a context manager
    yielding a connection (dict rows) that commits when the block ends cleanly."""

    def __init__(self, connect: Callable[[], AbstractContextManager], base_url: str):
        self._connect = connect
        self._base_url = base_url.rstrip("/")
        self.resource_url = f"{self._base_url}/mcp"

    async def _run(self, fn, *args):
        def call():
            # The library's error types are frozen dataclasses, which can't pass through a context
            # manager's exit; carry one out of the block (nothing was written) and raise it after.
            error = None
            with self._connect() as conn:
                try:
                    return fn(conn, *args)
                except (RegistrationError, AuthorizeError, TokenError) as exc:
                    error = exc
            raise error
        return await anyio.to_thread.run_sync(call)

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        if ":" in client_id:
            from pmo_agents.config import settings
            from pmo_agents.mcp_cimd import CimdError, fetch_client, validate_url
            if not settings.mcp_cimd_enabled:
                return None
            try:
                validate_url(client_id)
                cached = await self._run(_cached_cimd, client_id)
                if cached:
                    return cached
                info, ttl = await anyio.to_thread.run_sync(fetch_client, client_id)
                await self._run(_store_cimd, info, ttl)
                return info
            except (CimdError, ValidationError):
                return None  # Never fall back to stale metadata or register a failed URL client.
        return await self._run(_client, client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        await self._run(_register, client_info)

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if not resource_matches(params.resource, self.resource_url):
            raise AuthorizeError("invalid_target", "Name the Ondatrace MCP resource from its discovery metadata.")
        params = params.model_copy(update={"resource": self.resource_url})
        from pmo_agents.mcp_cimd import CimdClientInfo, request_redirect
        raw_redirect = request_redirect.get() if isinstance(client, CimdClientInfo) else None
        if isinstance(client, CimdClientInfo) and raw_redirect is None:
            raise AuthorizeError("invalid_request", "A validated CIMD redirect address is required.")
        request_id = await self._run(_start_request, client.client_id, params, raw_redirect)
        return f"{self._base_url}/mcp/approve/{request_id}"

    async def cimd_code_redirect_matches(self, client_id, code, redirect):
        def check(conn):
            row = _live_token(conn, code, "code")
            if row is None or row["client_id"] != client_id:
                return False
            raw = row["params"].get("cimd_redirect_uri")
            if raw is None:
                return False
            return redirect == raw or (redirect is None and not row["params"].get("redirect_uri_provided_explicitly"))
        return await self._run(check)

    async def load_authorization_code(self, client, authorization_code: str) -> GrantAuthorizationCode | None:
        def load(conn):
            row = _live_token(conn, authorization_code, "code")
            if row is None or row["client_id"] != client.client_id:
                return None
            p = row["params"]
            if not resource_matches(p.get("resource"), self.resource_url) or "read" not in row["scopes"]:
                return None
            return GrantAuthorizationCode(
                code=authorization_code, scopes=list(row["scopes"]), expires_at=row["expires_at"].timestamp(),
                client_id=row["client_id"], code_challenge=p["code_challenge"], redirect_uri=p["redirect_uri"],
                redirect_uri_provided_explicitly=p["redirect_uri_provided_explicitly"], resource=p.get("resource"),
                subject=str(row["user_id"]), grant_id=str(row["grant_id"]),
            )
        return await self._run(load)

    async def exchange_authorization_code(self, client, authorization_code: GrantAuthorizationCode) -> OAuthToken:
        def exchange(conn):
            row = _live_token(conn, authorization_code.code, "code")
            if (row is None or row["client_id"] != client.client_id
                    or not resource_matches(row["params"].get("resource"), self.resource_url)
                    or "read" not in row["scopes"]):
                raise TokenError("invalid_grant", "This authorization is no longer valid. Connect again.")
            if not _use(conn, authorization_code.code, "code"):
                raise TokenError("invalid_grant", "This code was already used.")
            return _issue(conn, str(row["grant_id"]), list(row["scopes"]), self.resource_url)
        return await self._run(exchange)

    async def load_refresh_token(self, client, refresh_token: str) -> GrantRefreshToken | None:
        def load(conn):
            row = _live_token(conn, refresh_token, "refresh")
            if row is None:
                # A refresh token presented after it was already used was copied: end the grant.
                used = conn.execute(
                    "SELECT grant_id FROM mcp_tokens WHERE token_hash = %s AND kind = 'refresh' AND used_at IS NOT NULL",
                    (_hash(refresh_token),),
                ).fetchone()
                if used:
                    revoke_grant(conn, str(used["grant_id"]))
                return None
            scopes = _token_scopes(row)
            if (row["client_id"] != client.client_id or scopes is None
                    or not resource_matches(row["params"].get("resource"), self.resource_url)):
                return None
            return GrantRefreshToken(
                token=refresh_token, client_id=row["client_id"], scopes=scopes, resource=self.resource_url,
                expires_at=int(row["expires_at"].timestamp()), subject=str(row["user_id"]), grant_id=str(row["grant_id"]),
            )
        return await self._run(load)

    async def exchange_refresh_token(self, client, refresh_token: GrantRefreshToken, scopes: list[str]) -> OAuthToken:
        if any(s not in refresh_token.scopes for s in scopes or []):
            raise TokenError("invalid_scope", "An assistant can't gain access it wasn't approved for.")

        def exchange(conn):
            row = _live_token(conn, refresh_token.token, "refresh")
            if row is None:
                # Preserve replay revocation even when another request consumed the token
                # after the SDK loaded it. Revocation/membership loss must not mint tokens.
                used = conn.execute("SELECT grant_id FROM mcp_tokens WHERE token_hash=%s AND kind='refresh' AND used_at IS NOT NULL",
                                    (_hash(refresh_token.token),)).fetchone()
                if used:
                    revoke_grant(conn, str(used["grant_id"]))
                return None
            current_scopes = _token_scopes(row)
            if (row["client_id"] != client.client_id or current_scopes is None
                    or not resource_matches(row["params"].get("resource"), self.resource_url)):
                raise TokenError("invalid_grant", "This refresh token is no longer valid. Connect again.")
            requested = scopes or current_scopes
            if "read" not in requested or any(s not in current_scopes for s in requested):
                raise TokenError("invalid_scope", "Use only the access approved for this token.")
            if not _use(conn, refresh_token.token, "refresh"):
                # Copied and used twice: end the grant (committed, so the error below can't undo it).
                revoke_grant(conn, refresh_token.grant_id)
                return None
            return _issue(conn, str(row["grant_id"]), requested, self.resource_url)
        issued = await self._run(exchange)
        if issued is None:
            raise TokenError("invalid_grant", "This refresh token was already used.")
        return issued

    async def load_access_token(self, token: str) -> AccessGrantToken | None:
        def load(conn):
            row = _live_token(conn, token, "access")
            if row is None:
                return None
            scopes = _token_scopes(row)
            if scopes is None or not resource_matches(row["params"].get("resource"), self.resource_url):
                return None
            # Suggest is honoured only while the customer's rollout allows it, whatever the token says.
            scopes = mcp_rollout.permitted_scopes(conn, str(row["org_id"]), scopes, str(row["user_id"]))
            if "read" not in scopes:
                return None
            if row["last_used_at"] is None or row["last_used_at"] < _now() - LAST_USED_EVERY:
                conn.execute("UPDATE mcp_grants SET last_used_at = now() WHERE id = %s", (row["grant_id"],))
            return AccessGrantToken(
                token=token, client_id=row["client_id"], scopes=scopes,
                expires_at=int(row["expires_at"].timestamp()), resource=self.resource_url,
                subject=str(row["user_id"]), claims={"org_id": str(row["org_id"])}, grant_id=str(row["grant_id"]),
            )
        return await self._run(load)

    async def revoke_token(self, token) -> None:
        grant_id = getattr(token, "grant_id", None)
        if grant_id:
            await self._run(revoke_grant, grant_id)


def expire_old(conn) -> int:
    """Delete expired codes, tokens and sign-in requests (a maintenance chore)."""
    n = conn.execute("DELETE FROM mcp_tokens WHERE expires_at < now() - interval '1 day'").rowcount
    n += conn.execute("DELETE FROM mcp_auth_requests WHERE expires_at < now()").rowcount
    # Assistants that registered but nobody ever approved (registration needs no sign-in): drop them after a week.
    n += conn.execute(
        "DELETE FROM mcp_clients c WHERE c.created_at < now() - interval '7 days' "
        "AND NOT EXISTS (SELECT 1 FROM mcp_grants g WHERE g.client_id = c.client_id) "
        "AND NOT EXISTS (SELECT 1 FROM mcp_auth_requests r WHERE r.client_id = c.client_id)").rowcount
    return n


