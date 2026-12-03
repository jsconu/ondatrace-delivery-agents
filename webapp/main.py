"""FastAPI app for the Ondatrace web UI. Real per-user login exists (webapp/auth.py) -- each user
is scoped to specific orgs via user_orgs. Design-partner access is invite-only; operators provision isolated pilot organizations and users. Each org membership carries a real role
(Owner/Member, webapp/routes/members.py) plus two per-member area toggles (Portfolio/Projects) --
an Owner always has full access; a Member's own toggles are enforced in require_org_access itself
via a URL-prefix check, covering every current and future route under /portfolio and /projects
with no per-route changes needed. Still no SSO.

Run: `uvicorn webapp.main:app --reload --port 8000` from the repo root, then browse to
http://localhost:8000/orgs.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote
from uuid import UUID

from fastapi import Depends, FastAPI, Request
from fastapi.responses import FileResponse, RedirectResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.concurrency import run_in_threadpool

import time

from pmo_agents import mcp_rollout, pilot_scope, pilot_setup
from pmo_agents.analytics.tools import record_page_view, resolve_user_id
from pmo_agents.config import settings
from pmo_agents.db import get_conn
from pmo_agents.observability import init_sentry
from webapp import access_log
from webapp.auth import (
    LAST_ORG_COOKIE, SESSION_COOKIE_NAME, NotAuthenticatedError, NotOnFreePlan, PilotSetupRequired, TermsNotAcceptedError,
    TwoFactorSetupRequired,
)
from webapp.templating import templates
from webapp.deps import CommitBeforeResponse, VoiceNotSetUp, get_db
from webapp.org_access import BillingRequiredError
from webapp.csrf import csrf_middleware
from webapp.security_headers import SecurityHeaders
from webapp.mcp_http import mount as mount_mcp
from webapp.routes import pilot_setup as pilot_setup_routes
from webapp.routes import signup as signup_routes
from webapp.routes import tutorial as tutorial_routes
from webapp.routes import settings as settings_routes
from webapp.routes import meeting_platforms as meeting_platform_routes
from webapp.routes import app_install, support, support_cases
from webapp.routes import portfolio_reviews as portfolio_review_routes
from webapp.routes import time_check
from webapp.routes import weekly_status as weekly_status_routes
from webapp.routes import pilot_usage as pilot_usage_routes
from webapp.routes import attention_actions, discovery, sources_page
from webapp.routes import site_visits as site_visit_routes
from webapp.routes import (
    accounts, activity, admin_analytics, admin_jobs, analytics_optout, auth, automation, backlog,
    billing, calendar_oauth, calendar_settings, coaching, connectors, daily_focus, decisions, industry, docs_oauth, docs_settings,
    drafts, email_oauth, email_settings, feedback, getting_started,
    help, help_voice, intake, intake_voice, jira_sites, kantata, mcp_admin, mcp_sign_in, meetings, members, memory, metrics, milestone_changes,
    notifications, onboarding, orgs, portfolio, project_import, project_reports, projects,
    resources, schedule,
    salesforce_oauth, secret_game, send_mode, slack_events, slack_oauth, task_updates, teams_oauth, terms, text_size, theme,
)

_STATIC_DIR = Path(__file__).parent / "static"

# Crash reporting via Sentry (see pmo_agents/observability.py -- shared with every CLI agent's own
# entry point) -- captures every unhandled exception (a real 5xx, not an expected redirect/404/403)
# with its full stack trace, request context, and the user who hit it (see
# webapp/auth.py::get_current_user's sentry_sdk.set_user call), then alerts per the Sentry
# project's own notification settings. No explicit `integrations=[...]` needed: sentry_sdk
# auto-enables FastApiIntegration/StarletteIntegration once it detects fastapi/starlette are
# installed, and their default failed_request_status_codes (500-599) already excludes our 3
# expected-control-flow exception handlers below (redirects, never 5xx) and ordinary
# HTTPException(404)/(403) pages -- only genuine crashes get reported.
init_sentry("webapp")
# No query strings (OAuth codes, email addresses in messages) in the access log (webapp/access_log.py).
access_log.install()

# docs_url/redoc_url disabled -- this is a server-rendered web UI, not an API product (nothing
# consumes FastAPI's own auto-generated Swagger/ReDoc pages), and /docs collides with this app's
# own real "My Docs" export settings page (Phase 55).
app = FastAPI(title="Ondatrace", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")


# Root-level icons. Pages link /static/icons/..., but MCP clients, connector directories and favicon services
# ask the host root, and a 404 there leaves them showing whatever logo they cached before.
_ICON_CACHE = {"Cache-Control": "public, max-age=86400"}


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> FileResponse:
    return FileResponse(_STATIC_DIR / "icons" / "favicon.ico", media_type="image/x-icon", headers=_ICON_CACHE)


@app.get("/apple-touch-icon.png", include_in_schema=False)
def apple_touch_icon() -> FileResponse:
    return FileResponse(_STATIC_DIR / "icons" / "apple-touch-icon.png", media_type="image/png", headers=_ICON_CACHE)
app.include_router(auth.router)
app.include_router(signup_routes.router)
app.include_router(tutorial_routes.router)
app.include_router(app_install.router)
app.include_router(time_check.router)
app.include_router(weekly_status_routes.router)
app.include_router(portfolio_review_routes.router)
app.include_router(pilot_usage_routes.router)
app.include_router(billing.router)
app.include_router(theme.router)
app.include_router(text_size.router)
app.include_router(send_mode.router)
app.include_router(terms.router)
app.include_router(onboarding.router)
app.include_router(orgs.router)
app.include_router(members.router)
app.include_router(automation.router)
app.include_router(memory.router)
app.include_router(meetings.router)
app.include_router(getting_started.router)
app.include_router(drafts.router)
app.include_router(portfolio.router)
app.include_router(daily_focus.router)
app.include_router(sources_page.router)
app.include_router(attention_actions.router)
app.include_router(discovery.router)
app.include_router(kantata.router)
app.include_router(teams_oauth.router)
app.include_router(decisions.router)
app.include_router(coaching.router)
app.include_router(industry.router)
app.include_router(jira_sites.router)
app.include_router(accounts.router)
app.include_router(project_import.router)  # registered before projects.router -- its literal
# "/orgs/{org_id}/projects/import" path must be tried before projects.py's dynamic
# "/orgs/{org_id}/projects/{project_id}" catch-all, since Starlette resolves routes in
# registration order, not by literal-vs-dynamic specificity.
app.include_router(projects.router)
app.include_router(project_reports.router)
app.include_router(backlog.router)
app.include_router(schedule.router)
app.include_router(resources.router)
app.include_router(metrics.router)
app.include_router(task_updates.router)
app.include_router(milestone_changes.router)
app.include_router(intake.router)
app.include_router(intake_voice.router)
app.include_router(activity.router)
app.include_router(notifications.router)
app.include_router(support.router)
app.include_router(support_cases.router)
app.include_router(help.router)
app.include_router(help_voice.router)
app.include_router(feedback.router)
app.include_router(connectors.router)
app.include_router(slack_oauth.router)
app.include_router(salesforce_oauth.router)
app.include_router(slack_events.router)
app.include_router(secret_game.router)
app.include_router(analytics_optout.router)
app.include_router(admin_analytics.router)
app.include_router(site_visit_routes.router)
app.include_router(admin_jobs.router)
app.include_router(mcp_admin.router)
app.include_router(calendar_settings.router)
app.include_router(calendar_oauth.router)
app.include_router(email_settings.router)
app.include_router(email_oauth.router)
app.include_router(docs_settings.router)
app.include_router(docs_oauth.router)

app.include_router(mcp_sign_in.router)
app.include_router(pilot_setup_routes.router)
app.include_router(settings_routes.router)
app.include_router(meeting_platform_routes.router)
# The MCP server over HTTPS with per-person sign-in; after every other route (webapp/mcp_http.py).
# While it's paused for the pilot, _paused_for_pilot below answers its endpoints instead.
mcp_http = mount_mcp(app)
_MCP_PATHS = frozenset(mcp_http.paths) if mcp_http else frozenset()

# Registered first, so it's the innermost middleware (see webapp/deps.py).
app.add_middleware(CommitBeforeResponse)

# Registered as a plain function call (not the @app.middleware("http") decorator) since
# csrf_middleware is defined in its own module (webapp/csrf.py), not here.
app.middleware("http")(csrf_middleware)

# Outside CommitBeforeResponse, so it only touches headers on the way out (webapp/security_headers.py).
app.add_middleware(SecurityHeaders)


@app.middleware("http")
async def _paused_for_pilot(request: Request, call_next):
    """Block paused features and unpurchased add-ons before any page or action runs.

    Paid add-ons always need their own organization entitlement, regardless of pilot switches.
    """
    name = pilot_scope.feature_name_for_request(request.url.path, request.method)
    feature = (pilot_scope.FEATURES[name] if name is not None and
               (name in pilot_scope.ADDONS or pilot_scope.paused(name)) else None)
    if feature is not None and await run_in_threadpool(_bought_addon, request):
        feature = None  # a paid add-on this team bought; the route still checks who is asking
    if feature is None and request.url.path in _MCP_PATHS and pilot_scope.paused("mcp"):
        feature = pilot_scope.FEATURES["mcp"]
    # While assistants are paused for everyone, a named customer can still be enabled (pmo_agents/mcp_rollout.py).
    # This only keeps the doors open once any customer is enabled; who may actually use them is decided per
    # organization at sign-in, on every bearer request and on every tool call.
    if (feature is not None and (name == "mcp" or request.url.path in _MCP_PATHS)
            and await run_in_threadpool(_mcp_rollout_open)):
        feature = None
    if feature is None:
        source = await run_in_threadpool(_blocked_source, request)
        if source is None:
            return await call_next(request)
        org = request.url.path.split("/")[2] if request.url.path.startswith("/orgs/") else None
        return templates.TemplateResponse(
            request, "source_not_chosen.html",
            {"source": source, "back": f"/orgs/{org}/sources" if org else "/account/connections"}, status_code=403)
    accept = request.headers.get("accept", "")
    if request.method != "GET" or ("application/json" in accept and "text/html" not in accept):
        return JSONResponse({"error": f"{feature.label} isn't available for this team."}, status_code=404)
    org = request.url.path.split("/")[2] if request.url.path.startswith("/orgs/") else None
    back = f"/orgs/{org}/today" if org else "/orgs"
    addon = name in pilot_scope.ADDONS
    return templates.TemplateResponse(request, "feature_paused.html",
                                      {"feature": feature, "back": back, "addon": addon, "org_id": org,
                                       "connect_in_claude": name == "direct_connectors"},
                                      status_code=404)


_ROLLOUT_OPEN_TTL = 5.0
_rollout_open_cache: tuple[float, bool] = (0.0, False)


def _mcp_rollout_open() -> bool:
    """Is at least one customer enabled for assistants? Cached for a few seconds so this is not a database
    read on every request; per-organization checks elsewhere are never cached."""
    global _rollout_open_cache
    now = time.monotonic()
    if now - _rollout_open_cache[0] < _ROLLOUT_OPEN_TTL:
        return _rollout_open_cache[1]
    try:
        with _tracking_conn() as conn:
            open_ = mcp_rollout.any_active(conn)
    except Exception:
        open_ = False  # fail closed: the feature stays paused if the check cannot run
    _rollout_open_cache = (now, open_)
    return open_


def _blocked_source(request: Request):
    """A source the person's pilot organization didn't choose (pmo_agents/pilot_setup.py), or None.
    Only requests that start connecting a source touch the database."""
    if pilot_setup.source_for_path(request.url.path) is None:
        return None
    with _tracking_conn() as conn:
        token = request.cookies.get(SESSION_COOKIE_NAME)
        user_id = resolve_user_id(conn, token) if token else None
        return pilot_setup.blocked_source(conn, request.url.path, user_id)


def _bought_addon(request: Request) -> bool:
    """Whether this request belongs to a paid add-on its organization has enabled."""
    name = pilot_scope.feature_name_for_request(request.url.path, request.method)
    parts = request.url.path.split("/")
    if name not in pilot_scope.ADDONS or len(parts) < 3 or parts[1] != "orgs":
        return False
    try:
        org_id = str(UUID(parts[2]))
    except ValueError:
        return False
    with _tracking_conn() as conn:
        return pilot_scope.org_has_addon(conn, org_id, name)


def _tracking_conn():
    """Real path: a fresh pooled connection via get_conn(). Middleware runs outside FastAPI's
    normal Depends() resolution, so app.dependency_overrides can't reach it the way get_db is
    overridden for every route -- tests instead monkeypatch this module-level function directly
    (see tests/webapp/conftest.py) to return a nullcontext wrapping the shared pg_conn fixture
    connection, so tracking writes land in the same isolated, rolled-back transaction as
    everything else a test does, rather than silently hitting the real dev database pool (a
    different physical database than pmo_agents_test) through a connection the test can't see or
    clean up."""
    return get_conn()


@app.middleware("http")
async def _remember_org(request: Request, call_next):
    """Remembers the organization a person last opened, so pages without one in their address (My
    Docs, account pages) can still show that organization's sidebar (webapp/auth.py::_set_nav_org)."""
    response = await call_next(request)
    org_id = getattr(request.state, "remember_org", None)
    if org_id and request.cookies.get(LAST_ORG_COOKIE) != org_id:
        response.set_cookie(LAST_ORG_COOKIE, org_id, httponly=True, samesite="lax",
                            secure=(settings.app_env != "local"), max_age=60 * 60 * 24 * 365)
    return response


@app.middleware("http")
async def _track_page_view(request: Request, call_next):
    """The one piece of usage tracking in this app: every GET response (except static assets)
    records a page view for the logged-in user, unless they've opted out. Runs as real middleware
    (not a per-route dependency) specifically so no route file needs any code to support it --
    the tradeoff is that middleware doesn't get FastAPI's automatic thread-pool offloading for
    sync route handlers for free, so the actual DB work is explicitly pushed to a worker thread
    via run_in_threadpool rather than blocking the event loop."""
    response = await call_next(request)
    if (request.method == "GET" and not request.url.path.startswith("/static/")
            and request.url.path not in ("/favicon.ico", "/apple-touch-icon.png")):
        await run_in_threadpool(_record_page_view_safe, request)
        if request.url.path in site_visit_routes.APP_PAGES and response.status_code == 200:
            await run_in_threadpool(_record_site_visit_safe, request)
    return response


def _record_site_visit_safe(request: Request) -> None:
    """The public signup and sign-in pages, counted without cookies for every visitor
    (webapp/routes/site_visits.py). Never raises."""
    try:
        with _tracking_conn() as conn:
            site_visit_routes.record_request(conn, request)
            conn.commit()
    except Exception:
        pass


def _record_page_view_safe(request: Request) -> None:
    """Never raises past this point -- a tracking failure must never break the real page it's
    attached to."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return
    try:
        with _tracking_conn() as conn:
            user_id = resolve_user_id(conn, token)
            if user_id is not None:
                record_page_view(conn, user_id, request.url.path)
            conn.commit()
    except Exception:
        pass


@app.exception_handler(NotAuthenticatedError)
def _redirect_to_login(request: Request, exc: NotAuthenticatedError):
    return RedirectResponse(url=f"/login?next={quote(request.url.path)}", status_code=303)


@app.exception_handler(PilotSetupRequired)
def _redirect_to_pilot_setup(request: Request, exc: PilotSetupRequired):
    return RedirectResponse(url=f"{exc.setup_path}?next={quote(exc.next_path)}", status_code=303)


@app.exception_handler(TwoFactorSetupRequired)
def _redirect_to_two_factor_setup(request: Request, exc: TwoFactorSetupRequired):
    return RedirectResponse(url=f"/account/security?next={quote(exc.next_path)}", status_code=303)


@app.exception_handler(NotOnFreePlan)
def _not_on_free_plan(request: Request, exc: NotOnFreePlan):
    if exc.destination and request.method == "GET":
        return RedirectResponse(url=exc.destination, status_code=303)
    if request.method != "GET" or "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"error": "This isn't part of the free plan."}, status_code=404)
    return templates.TemplateResponse(request, "not_on_free_plan.html", {"org_id": exc.org_id}, status_code=404)


@app.exception_handler(TermsNotAcceptedError)
def _redirect_to_terms(request: Request, exc: TermsNotAcceptedError):
    return RedirectResponse(url=f"/terms?next={quote(request.url.path)}", status_code=303)


@app.exception_handler(VoiceNotSetUp)
def _voice_not_set_up(request: Request, exc: VoiceNotSetUp):
    """A voice link was clicked (or a voice endpoint called) while voice is off in this version."""
    accept = request.headers.get("accept", "")
    if request.method != "GET" or ("application/json" in accept and "text/html" not in accept):
        return JSONResponse({"error": "Voice isn't set up in this version of Ondatrace."}, status_code=404)
    back = request.url.path.rsplit("/voice", 1)[0] or "/help"
    return templates.TemplateResponse(request, "voice_not_set_up.html", {"back": back}, status_code=404)


@app.exception_handler(StarletteHTTPException)
async def _not_found_page(request: Request, exc: StarletteHTTPException):
    """A browser that asks for a page that doesn't exist gets a plain page instead of JSON. Everything
    else (other errors, API callers, tests) gets FastAPI's usual response."""
    if exc.status_code == 404 and request.method == "GET" and "text/html" in request.headers.get("accept", ""):
        return templates.TemplateResponse(request, "not_found.html", {}, status_code=404)
    if _is_browser_form_post(request) and exc.status_code in (400, 403, 409) and isinstance(exc.detail, str):
        return templates.TemplateResponse(request, "form_error.html", {"message": exc.detail, "back": _back_link(request)},
                                          status_code=exc.status_code)
    return await http_exception_handler(request, exc)


def _is_browser_form_post(request: Request) -> bool:
    """A person pressing a button in a browser, not a script or the Claude card: they get a page, not raw JSON."""
    return request.method == "POST" and "text/html" in request.headers.get("accept", "")


def _back_link(request: Request) -> str:
    """Where "Go back" leads: the page the form was on, when it is one of ours."""
    from urllib.parse import urlparse
    ref = urlparse(request.headers.get("referer", ""))
    host = request.headers.get("host", "")
    return ref.path + (f"?{ref.query}" if ref.query else "") if ref.path.startswith("/") and ref.netloc == host else "/orgs"


@app.exception_handler(RequestValidationError)
async def _form_validation_error(request: Request, exc: RequestValidationError):
    if not _is_browser_form_post(request):
        return await request_validation_exception_handler(request, exc)
    fields = []
    for err in exc.errors():
        name = str(err["loc"][-1]).replace("_", " ")
        if name not in fields:
            fields.append(name)
    message = "Please fill in: " + ", ".join(fields) + "." if fields else "Something in the form wasn't right."
    return templates.TemplateResponse(request, "form_error.html", {"message": message, "back": _back_link(request)},
                                      status_code=422)


@app.exception_handler(BillingRequiredError)
def _redirect_to_billing_setup(request: Request, exc: BillingRequiredError):
    return RedirectResponse(url=exc.destination, status_code=303)


@app.get("/healthz")
def healthz(conn=Depends(get_db)):
    """Deployment health endpoint for platform checks and pilot smoke tests.

    Returns no environment details or secrets; a successful DB round-trip is enough to prove the
    web process can reach the schema it depends on.
    """
    conn.execute("SELECT 1").fetchone()
    return {"status": "ok"}


@app.get("/")
def root(request: Request):
    """Signed-in people go straight to their work. Everyone else sees a short public description of
    Ondatrace with links to the privacy notice and terms, which Google and Zoom review."""
    if request.cookies.get(SESSION_COOKIE_NAME):
        return RedirectResponse(url="/orgs")
    return templates.TemplateResponse(request, "home.html", {})

