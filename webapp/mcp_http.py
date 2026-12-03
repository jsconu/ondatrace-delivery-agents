"""The Ondatrace MCP server over HTTPS, with per-person sign-in, served by the web app itself.

An assistant connects to `<site>/mcp`. The MCP library's sign-in endpoints (/authorize, /token,
/register, /revoke and the two /.well-known metadata documents) and the /mcp endpoint are routed
here; the person approves the assistant on /mcp/approve/<id> (webapp/routes/mcp_sign_in.py), a normal
signed-in page. Storage and the rules for tokens are in pmo_agents/mcp_auth.py; the tools and what
each person may see or do are in pmo_agents/mcp_server.py.

Needs the site's public address (APP_BASE_URL), which the tokens and metadata name. Without it,
outside local development, none of this is served.

The MCP library's session manager can start only once per server instance, so every app start (each
test client too) builds a fresh MCP server; requests before that use one built at import, which is
enough for the sign-in endpoints.
"""
from __future__ import annotations

from contextlib import asynccontextmanager, contextmanager

import anyio
from fastapi import HTTPException

from mcp.server.auth.routes import build_resource_metadata_url, build_metadata
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.transport_security import TransportSecuritySettings
from starlette.routing import Route
from starlette.responses import JSONResponse
from urllib.parse import parse_qs

from pmo_agents.config import settings
from pmo_agents.mcp_auth import SCOPES, OndatraceOAuthProvider, resource_matches
from pmo_agents.mcp_server import build_server, token_identity


# Anyone on the internet can call these two before signing in (dynamic client registration, and starting an
# authorization), and each writes a row. Limit them per client address, in the same shared table the login page
# uses (webapp/rate_limit.py), and keep a registration small.
_ANONYMOUS_LIMITS = {
    ("/register", "POST"): ("mcp_register", 60, 3600),
    ("/authorize", "GET"): ("mcp_authorize", 120, 3600),
    ("/authorize", "POST"): ("mcp_authorize", 120, 3600),
    ("/token", "POST"): ("mcp_token", 240, 3600),
    ("/revoke", "POST"): ("mcp_revoke", 120, 3600),
}
MAX_REGISTRATION_BYTES = 16384
# Older hosts retain their JSON tool error/reconnect flow. These revisions specify runtime step-up.
STEP_UP_PROTOCOLS = frozenset({"2025-11-25", "2026-07-28"})


def base_url() -> str | None:
    if settings.app_base_url:
        return settings.app_base_url.rstrip("/")
    return "http://localhost:8000" if settings.app_env == "local" else None


@contextmanager
def _pooled_connection():
    from pmo_agents.db import get_conn
    with get_conn() as conn:
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise


class McpHttp:
    def __init__(self, url: str, connect=_pooled_connection, db_connect=None):
        self.provider = OndatraceOAuthProvider(connect, url)
        # `decide` is only offered while approving from an assistant is switched on for this deployment.
        advertised = [s for s in SCOPES if s != "decide" or settings.mcp_decide_enabled]
        self.auth = AuthSettings(
            issuer_url=url,
            resource_server_url=self.provider.resource_url,
            validate_token_resource=True,
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=advertised, default_scopes=advertised,
            ),
            revocation_options=RevocationOptions(enabled=True),
            # No required scope: assistants request what the resource metadata advertises, and listing
            # only "read" there kept them from ever asking for "suggest". Every approval includes read,
            # and each tool checks the scope it needs (mcp_server.build_server).
            required_scopes=None,
        )
        self._db_connect = db_connect
        self._app = self._build()[1]

    def _build(self):
        server = build_server(identity=token_identity, auth=self.auth, auth_server_provider=self.provider,
                              connect=self._db_connect)
        # Bearer tokens, not cookies, guard every call, so the localhost-only Host check the library
        # applies by default doesn't fit a public site.
        app = server.streamable_http_app(
            streamable_http_path="/mcp", stateless_http=True, json_response=True,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
        return server, app

    @property
    def paths(self) -> list[str]:
        return [route.path for route in self._app.routes]

    async def _too_many(self, scope, receive, send) -> bool:
        """Answer 429 and return True when this anonymous request is over its limit."""
        rule = _ANONYMOUS_LIMITS.get((scope.get("path"), scope.get("method")))
        if rule is None:
            return False
        from starlette.requests import Request
        from webapp.rate_limit import check_rate_limit
        bucket, maximum, window = rule
        try:
            await anyio.to_thread.run_sync(check_rate_limit, Request(scope), bucket, maximum, window)
        except HTTPException:
            await JSONResponse(
                {"error": "temporarily_unavailable", "error_description": "Too many requests. Try again later."},
                status_code=429, headers={"Retry-After": str(window // 6), "Cache-Control": "no-store"})(scope, receive, send)
            return True
        return False

    async def __call__(self, scope, receive, send):
        from pmo_agents.mcp_cimd import request_redirect
        reset = request_redirect.set(None)
        try:
            await self._handle_request(scope, receive, send)
        finally:
            request_redirect.reset(reset)

    async def _handle_request(self, scope, receive, send):
        headers = dict(scope.get("headers", []))
        if (scope["type"] != "http" or scope.get("path") != "/mcp" or scope.get("method") != "POST"
                or headers.get(b"mcp-protocol-version", b"").decode("latin-1") not in STEP_UP_PROTOCOLS):
            await self._dispatch(scope, receive, send)
            return
        from pmo_agents.mcp_scope_challenge import ScopeChallenge, current_challenge, SUGGEST_PERMISSION_GUIDANCE
        challenge = ScopeChallenge()
        reset = current_challenge.set(challenge)
        replaced = False

        async def challenged_send(message):
            nonlocal replaced
            if replaced:
                return  # The SDK's original denied tool response has been replaced by the OAuth response.
            if message["type"] == "http.response.start":
                if challenge.suggest_required and message["status"] == 200:
                    replaced = True
                    metadata = build_resource_metadata_url(self.auth.resource_server_url)
                    await JSONResponse(
                        {"error": "insufficient_scope", "error_description": SUGGEST_PERMISSION_GUIDANCE},
                        status_code=403, headers={
                            "WWW-Authenticate": f'Bearer error="insufficient_scope", scope="read suggest", resource_metadata="{metadata}"',
                            "Cache-Control": "no-store", "Pragma": "no-cache",
                        })(scope, receive, send)
                    return
                if message["status"] == 401:
                    # New clients can begin with read rather than requesting the entire advertised scope list.
                    updated = []
                    for key, value in message.get("headers", []):
                        if key.lower() == b"www-authenticate" and b"scope=" not in value:
                            value += b', scope="read"'
                        updated.append((key, value))
                    message = {**message, "headers": updated}
            await send(message)

        try:
            await self._dispatch(scope, receive, challenged_send)
        finally:
            current_challenge.reset(reset)

    async def _dispatch(self, scope, receive, send):
        if scope["type"] == "http" and await self._too_many(scope, receive, send):
            return
        if (scope["type"] == "http" and scope.get("path") == "/.well-known/oauth-authorization-server"
                and scope.get("method") == "GET"):
            metadata = build_metadata(self.auth.issuer_url, None, self.auth.client_registration_options,
                                      self.auth.revocation_options)
            metadata.client_id_metadata_document_supported = settings.mcp_cimd_enabled
            await JSONResponse(metadata.model_dump(mode="json", exclude_none=True), headers={
                "Cache-Control": "no-store", "Access-Control-Allow-Origin": "*"})(scope, receive, send)
            return
        if scope["type"] == "http" and scope.get("path") == "/authorize" and scope.get("method") == "GET":
            try:
                params = parse_qs(scope.get("query_string", b"").decode("utf-8"), keep_blank_values=True, max_num_fields=50)
            except (ValueError, UnicodeError):
                await JSONResponse({"error": "invalid_request"}, status_code=400)(scope, receive, send)
                return
            if not await self._exact_cimd_redirect(params, scope, receive, send):
                return
        if scope["type"] == "http" and scope.get("path") in ("/register", "/authorize") and scope.get("method") == "POST":
            body = bytearray()
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                body.extend(message.get("body", b""))
                if len(body) > MAX_REGISTRATION_BYTES:
                    await JSONResponse({"error": "invalid_client_metadata", "error_description": "Registration is too large."},
                                       status_code=413, headers={"Cache-Control": "no-store"})(scope, receive, send)
                    return
                if not message.get("more_body", False):
                    break
            if scope.get("path") == "/authorize":
                if dict(scope.get("headers", [])).get(b"content-type", b"").split(b";", 1)[0] != b"application/x-www-form-urlencoded":
                    await JSONResponse({"error": "invalid_request"}, status_code=400)(scope, receive, send)
                    return
                try:
                    params = parse_qs(body.decode("utf-8"), keep_blank_values=True, max_num_fields=50)
                except (ValueError, UnicodeError):
                    await JSONResponse({"error": "invalid_request"}, status_code=400)(scope, receive, send)
                    return
                if not await self._exact_cimd_redirect(params, scope, receive, send):
                    return
            sent = False

            async def replay_registration():
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": bytes(body), "more_body": False}
                return await receive()
            await self._app(scope, replay_registration, send)
            return
        # SDK 2.3 parses resource on token requests but does not pass it to code/refresh
        # provider methods. Validate it before consuming either one-time credential.
        if scope["type"] == "http" and scope.get("path") == "/token" and scope.get("method") == "POST":
            async def reject(description, status=400, error="invalid_request"):
                await JSONResponse({"error": error, "error_description": description},
                                   status_code=status, headers={"Cache-Control":"no-store", "Pragma":"no-cache"})(scope, receive, send)
            headers = dict(scope.get("headers", []))
            if headers.get(b"content-type", b"").split(b";", 1)[0].strip().lower() != b"application/x-www-form-urlencoded":
                await reject("Use a form-encoded OAuth token request.")
                return
            body = bytearray()
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                body.extend(message.get("body", b""))
                if len(body) > 16384:
                    await reject("Token request is too large.", 413)
                    return
                if not message.get("more_body", False):
                    break
            try:
                params = parse_qs(body.decode("utf-8"), keep_blank_values=True, max_num_fields=50)
            except (UnicodeDecodeError, ValueError):
                await reject("Invalid OAuth token request.")
                return
            resources = params.get("resource", [])
            if len(resources) != 1 or not resource_matches(resources[0], self.provider.resource_url):
                await reject("Name the Ondatrace MCP resource from its discovery metadata.", error="invalid_target")
                return
            if not await self._exact_cimd_redirect(params, scope, receive, send):
                return
            delivered = False
            async def replay():
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {"type":"http.request", "body":bytes(body), "more_body":False}
                return await receive()
            await self._app(scope, replay, send)
            return
        await self._app(scope, receive, send)

    async def _exact_cimd_redirect(self, params, scope, receive, send):
        """The SDK parses URLs before comparing them; CIMD requires literal matching first."""
        ids = params.get("client_id", [])
        if any(":" in value for value in ids):
            client = await self.provider.get_client(ids[0]) if len(ids) == 1 else None
            redirects = params.get("redirect_uri", [])
            if (client is None or any(len(params.get(key, [])) > 1 for key in ("redirect_uri", "grant_type", "code"))
                    or (redirects and redirects[0] not in client.cimd_redirect_uris)):
                await JSONResponse({"error": "invalid_client", "error_description": "Invalid client metadata or redirect address."},
                                   status_code=400, headers={"Cache-Control": "no-store"})(scope, receive, send)
                return False
            if scope.get("path") == "/authorize":
                from pmo_agents.mcp_cimd import request_redirect
                if redirects:
                    request_redirect.set(redirects[0])
                elif len(client.cimd_redirect_uris) == 1:
                    request_redirect.set(client.cimd_redirect_uris[0])
            elif params.get("grant_type") == ["authorization_code"]:
                codes = params.get("code", [])
                raw = redirects[0] if redirects else None
                if len(codes) != 1 or not await self.provider.cimd_code_redirect_matches(ids[0], codes[0], raw):
                    await JSONResponse({"error": "invalid_grant", "error_description": "This code or redirect address is not valid."},
                                       status_code=400, headers={"Cache-Control": "no-store"})(scope, receive, send)
                    return False
        return True

    @asynccontextmanager
    async def lifespan(self):
        server, app = self._build()
        self._app = app
        async with server.session_manager.run():
            yield


def mount(app) -> McpHttp | None:
    """Route the MCP endpoints into the FastAPI app and run its session manager with the app."""
    url = base_url()
    if url is None:
        return None
    mcp_http = McpHttp(url)
    for path in mcp_http.paths:
        app.router.routes.append(Route(path, endpoint=mcp_http))
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(a):
        async with previous(a):
            async with mcp_http.lifespan():
                yield

    app.router.lifespan_context = lifespan
    return mcp_http

