"""Browser security headers, set once for the whole app. A header a route already set is left alone.

Every response:
- X-Content-Type-Options: nosniff, so a browser never guesses a file is script or HTML.
- Referrer-Policy: only our origin (never the path, which can hold ids) goes to other sites.
- Strict-Transport-Security outside local development, so browsers stick to HTTPS. Same test the
  session cookie uses for its Secure flag.

HTML pages also get:
- X-Frame-Options and frame-ancestors 'none', so no other site can show our pages in a frame and
  trick a click (clickjacking). Nothing in the app frames its own pages.
- Permissions-Policy: the microphone for our own voice features, nothing else.
- Cross-Origin-Opener-Policy, so a page we link out to can't reach back into ours.

Plain ASGI rather than BaseHTTPMiddleware so streamed responses (the MCP endpoint) pass through
untouched; only the response headers are looked at."""

from __future__ import annotations

from pmo_agents.config import settings

_ALL = [
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"strict-origin-when-cross-origin"),
]
_HTTPS = [(b"strict-transport-security", b"max-age=31536000")]
_HTML = [
    (b"x-frame-options", b"DENY"),
    (b"content-security-policy", b"frame-ancestors 'none'"),
    (b"permissions-policy", b"microphone=(self), camera=(), geolocation=(), payment=(), usb=()"),
    (b"cross-origin-opener-policy", b"same-origin"),
]


class SecurityHeaders:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                names = {name.lower() for name, _ in headers}
                content_type = next((v for n, v in headers if n.lower() == b"content-type"), b"")
                wanted = list(_ALL)
                if settings.app_env != "local":
                    wanted += _HTTPS
                if content_type.lower().startswith(b"text/html"):
                    wanted += _HTML
                headers += [(n, v) for n, v in wanted if n not in names]
                # Only anonymous static assets may be cached. This includes errors, redirects,
                # recovery-code pages, downloads, and authenticated/MCP responses of any type.
                request_headers = {n.lower(): v for n, v in scope.get("headers", [])}
                anonymous_static = (scope.get("path", "").startswith("/static/")
                                    and scope.get("method") in {"GET", "HEAD"}
                                    and not request_headers.get(b"authorization")
                                    and not request_headers.get(b"cookie"))
                if not anonymous_static:
                    replaced = {b"cache-control", b"pragma", b"expires", b"surrogate-control"}
                    headers = [(n, v) for n, v in headers if n.lower() not in replaced]
                    headers += [(b"cache-control", b"no-store, private"), (b"pragma", b"no-cache"),
                                (b"expires", b"0"), (b"surrogate-control", b"no-store")]
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)

