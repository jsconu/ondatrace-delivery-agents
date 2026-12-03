"""Cross-site request forgery protection via the double-submit-cookie pattern: a random token is
stored in a cookie AND echoed into every rendered POST form as a hidden field (see
webapp/templating.py's CSRFInjectingTemplates -- it rewrites the rendered HTML of every
<form method="post"> automatically, rather than requiring each of this app's ~86 existing forms
across ~40 templates to be edited by hand). A submitted request must carry a form field matching
the cookie -- a cross-site attacker can trick a victim's browser into sending our cookie
automatically, but same-origin policy means they can never read that cookie's value themselves, so
they can't produce a matching hidden field. Stateless -- no DB/session lookup needed, so this
protects login/signup too, not just already-authenticated actions.

Deliberately reads the raw body via `await request.body()` and parses out the one field it needs
by hand, rather than calling `await request.form()` -- confirmed directly against this project's
installed Starlette version (1.6.0) that `@app.middleware("http")`'s `_CachedRequest` can only
safely replay a request body for the downstream route handler when `.body()` was called; `.form()`
internally consumes `.stream()` instead, which `_CachedRequest` deliberately replaces with an
EMPTY body downstream once drained (to avoid downstream hanging) -- silently breaking every POST
route's own Form(...)/File(...) parsing. This bit immediately when first written (project_import's
own file-upload tests caught it), which is exactly why this comment exists.
"""

from __future__ import annotations

import hmac
import secrets

from fastapi import Request
from starlette.responses import PlainTextResponse

from pmo_agents.config import settings

CSRF_COOKIE_NAME = "csrf_token"
CSRF_FORM_FIELD = "csrf_token"

# A real signed-webhook caller (Stripe) has no cookie jar at all -- the double-submit check can
# never pass for it by design, and it doesn't need to: the webhook's own signature verification
# (webapp/routes/billing.py) is its real, independent protection against forgery.
_CSRF_EXEMPT_PREFIXES = ("/webhooks/",)
# The MCP endpoints (webapp/mcp_http.py) are called by assistant apps, not browser forms: /mcp needs
# a bearer token, and the OAuth endpoints are protected by PKCE and client checks. None of them read
# the session cookie, so there is nothing for a forged form to ride on.
# /site-visit is the homepage's visit beacon: it reads no cookie and changes nothing a person owns.
_CSRF_EXEMPT_PATHS = frozenset({"/mcp", "/token", "/register", "/revoke", "/site-visit"})


def _is_exempt(path: str) -> bool:
    return path in _CSRF_EXEMPT_PATHS or any(path.startswith(prefix) for prefix in _CSRF_EXEMPT_PREFIXES)


def _extract_urlencoded_field(body: bytes, field_name: str) -> str | None:
    from urllib.parse import parse_qs

    parsed = parse_qs(body.decode("utf-8", errors="replace"))
    values = parsed.get(field_name)
    return values[0] if values else None


def _extract_multipart_field(body: bytes, content_type: str, field_name: str) -> str | None:
    boundary = None
    for part in content_type.split(";"):
        part = part.strip()
        if part.startswith("boundary="):
            boundary = part[len("boundary="):].strip('"')
            break
    if not boundary:
        return None

    delimiter = ("--" + boundary).encode()
    needle = f'name="{field_name}"'.encode()
    for chunk in body.split(delimiter):
        if needle not in chunk:
            continue
        header_end = chunk.find(b"\r\n\r\n")
        if header_end == -1:
            continue
        value = chunk[header_end + 4:].rstrip(b"\r\n")
        return value.decode("utf-8", errors="replace")
    return None


async def csrf_middleware(request: Request, call_next):
    if not settings.csrf_protection_enabled:
        return await call_next(request)

    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    token = cookie_token or secrets.token_urlsafe(32)
    request.state.csrf_token = token

    if request.method in ("POST", "PUT", "PATCH", "DELETE") and not _is_exempt(request.url.path):
        content_type = request.headers.get("content-type", "")
        submitted = None
        if "multipart/form-data" in content_type:
            body = await request.body()
            submitted = _extract_multipart_field(body, content_type, CSRF_FORM_FIELD)
        elif "application/x-www-form-urlencoded" in content_type:
            body = await request.body()
            submitted = _extract_urlencoded_field(body, CSRF_FORM_FIELD)
        if not cookie_token or not submitted or not hmac.compare_digest(cookie_token, submitted):
            return PlainTextResponse(
                "Your session's security token is missing or has expired -- please reload the "
                "page and try again.",
                status_code=403,
            )

    response = await call_next(request)
    if cookie_token != token:
        response.set_cookie(
            CSRF_COOKIE_NAME, token, httponly=True, samesite="lax",
            secure=(settings.app_env != "local"), max_age=60 * 60 * 24 * 365,
        )
    return response
