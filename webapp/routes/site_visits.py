"""Website visit counts without cookies (pmo_agents/analytics/site_visits.py has the rules).

POST /site-visit is the homepage's beacon: ondatrace.com is a static site on GitHub Pages, so its pages send
`navigator.sendBeacon` here with the page path, the referring site and any utm_ tags. It is a plain-text body
(no CORS preflight) and only accepted from the homepage's own origins. It never reads or sets a cookie, so
it is exempt from the CSRF check, and it always answers 204 so it tells a caller nothing.

record_request() is how the app's own routes and middleware count their public pages and signup steps.
"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Request
from fastapi.responses import Response

from pmo_agents.analytics import site_visits
from pmo_agents.config import settings
from webapp.rate_limit import _client_ip

router = APIRouter()
log = logging.getLogger(__name__)

HOME_ORIGINS = frozenset({"https://ondatrace.com", "https://www.ondatrace.com"})
# Public app pages counted for every visitor, signed in or not. Signed-in use elsewhere is page_views.
APP_PAGES = frozenset({"/signup", "/login", "/signup/check-email", "/verify-email"})
_MAX_BODY = 2048


def _allowed_origin(origin: str) -> bool:
    if origin in HOME_ORIGINS:
        return True
    # Local runs and tests: a homepage served from localhost.
    return settings.app_env == "local" and origin.startswith(("http://localhost", "http://127.0.0.1"))


def record_request(conn, request: Request, *, site: str = "app", event: str = "view",
                   path: str | None = None, detail: str | None = None) -> None:
    """Count one page or step from an app request. Never raises: counting must not break the page.
    Runs in a savepoint so a failed insert can't spoil the caller's transaction."""
    try:
        q = request.query_params
        # Open the caller's transaction first, so the block below is a savepoint inside it rather
        # than a transaction of its own that commits on exit.
        conn.execute("SELECT 1")
        with conn.transaction():
            site_visits.record(
                conn, site=site, event=event, path=path or request.url.path,
                ip=_client_ip(request), user_agent=request.headers.get("user-agent", ""),
                referrer=request.headers.get("referer"), utm_source=q.get("utm_source"),
                utm_medium=q.get("utm_medium"), utm_campaign=q.get("utm_campaign"),
                ref=q.get("ref"), detail=detail,
            )
    except Exception:
        log.warning("site visit not recorded", exc_info=True)


@router.post("/site-visit")
async def homepage_beacon(request: Request):
    empty = Response(status_code=204)
    if not _allowed_origin(request.headers.get("origin", "")):
        return empty
    body = await request.body()
    if len(body) > _MAX_BODY:
        return empty
    try:
        data = json.loads(body or b"{}")
    except ValueError:
        return empty
    if not isinstance(data, dict):
        return empty

    def text(key):
        value = data.get(key)
        return value if isinstance(value, str) else None

    from starlette.concurrency import run_in_threadpool
    await run_in_threadpool(_record_beacon, request, text)
    return empty


def _record_beacon(request: Request, text) -> None:
    from webapp import main
    try:
        with main._tracking_conn() as conn:
            site_visits.record(
                conn, site="home", path=text("p"), ip=_client_ip(request),
                user_agent=request.headers.get("user-agent", ""), referrer=text("r"),
                utm_source=text("us"), utm_medium=text("um"), utm_campaign=text("uc"),
            )
            conn.commit()
    except Exception:
        log.warning("homepage visit not recorded", exc_info=True)
