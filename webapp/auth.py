"""Password hashing, sessions, and the FastAPI auth dependencies -- mirrors webapp/deps.py's role
as the DI/cross-cutting layer.

Sessions are a real Postgres table, not Starlette's SessionMiddleware: every other piece of app
state in this project already lives in Postgres, and a signed cookie can't be revoked server-side
(logout on a stateless cookie only clears the client's copy -- a stolen token stays valid until it
expires). A DB table gets real, immediate revocation for the same or less code and avoids adding
itsdangerous as a new dependency.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import sentry_sdk
from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response

from pmo_agents.config import settings
from pmo_agents.pilot_setup import SETUP_PATH, setup_step
from pmo_agents.plan import first_org_of, plan_for, user_is_free_only
from pmo_agents.project_members import resolve_today_scope, shows_per_source
from webapp.deps import get_db
from webapp.org_access import BillingRequiredError, attention_view, check_billing_gate, compute_header_context
from webapp.terms import TERMS_VERSION

SESSION_COOKIE_NAME = "session_token"
SESSION_TTL = timedelta(hours=8)  # documented default; settings may make it shorter/longer

_PBKDF2_ITERATIONS = 600_000
_SALT_BYTES = 16


def _token_digest(token: str) -> str:
    """One-way lookup value for bearer tokens stored server-side.

    The raw session/reset token exists only in the browser/email link. A database read alone should
    not yield a usable bearer credential.
    """
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class NotAuthenticatedError(Exception):
    """Raised by get_current_user when no valid session cookie/row exists. Caught by an
    app-level exception handler (registered in webapp/main.py) that redirects to /login -- this
    lets the redirect happen even when the exception originates deep inside dependency
    resolution, not just inside a route body."""


class NotOnFreePlan(Exception):
    """A free (Lite) account asked for a team page (pmo_agents/plan.py); webapp/main.py
    answers with the "not on the free plan" page."""

    def __init__(self, org_id: str, destination: str | None = None):
        self.org_id = org_id
        self.destination = destination   # set when the page has moved rather than gone
        super().__init__(org_id)


class PilotSetupRequired(Exception):
    """A pilot organization's first-visit questions aren't answered yet (pmo_agents/pilot_setup.py);
    webapp/main.py sends the person to them, then back where they were going."""

    def __init__(self, setup_path: str, next_path: str):
        self.setup_path, self.next_path = setup_path, next_path
        super().__init__(setup_path)


class TwoFactorSetupRequired(Exception):
    """settings.require_mfa is on and the signed-in person hasn't turned on two-factor login yet;
    webapp/main.py sends them to /account/security, then back where they were going."""

    def __init__(self, next_path: str):
        self.next_path = next_path
        super().__init__(next_path)


class TermsNotAcceptedError(Exception):
    """Raised when the logged-in user hasn't accepted the current TERMS_VERSION. Caught by an
    app-level exception handler (webapp/main.py) that redirects to /terms -- mirrors
    NotAuthenticatedError's redirect-from-deep-in-dependency-resolution pattern exactly."""


def hash_password(password: str) -> str:
    salt = os.urandom(_SALT_BYTES)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algo, iterations_s, salt_hex, hash_hex = stored_hash.split("$")
        salt, expected = bytes.fromhex(salt_hex), bytes.fromhex(hash_hex)
        iterations = int(iterations_s)
    except (ValueError, AttributeError):
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(dk, expected)


def create_session(conn, user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=settings.session_absolute_hours)
    conn.execute(
        "INSERT INTO sessions (token, user_id, expires_at) VALUES (%s, %s, %s)",
        (_token_digest(token), user_id, expires_at),
    )
    return token


def delete_session(conn, token: str) -> None:
    row = conn.execute(
        "DELETE FROM sessions WHERE token = %s RETURNING user_id", (_token_digest(token),)
    ).fetchone()
    if row:
        from pmo_agents.security_events import record
        record(conn, 'session_revoked', subject_user_id=row['user_id'])


def delete_all_sessions_for_user(conn, user_id: str) -> None:
    """Called after a password reset -- if the account's credentials were compromised, resetting
    the password alone would leave any already-stolen session token still valid until it expires
    on its own (up to the configured absolute lifetime later). Forces a fresh login everywhere."""
    count = conn.execute("DELETE FROM sessions WHERE user_id = %s", (user_id,)).rowcount
    from pmo_agents.security_events import record
    record(conn, 'sessions_revoked', subject_user_id=user_id, affected_count=count)


def list_sessions_for_user(conn, user_id: str, current_token: str | None) -> list[dict]:
    """Return timing metadata for this user's active session rows without exposing token hashes."""
    current_digest = _token_digest(current_token) if current_token else None
    rows = conn.execute(
        "SELECT id,token,created_at,last_seen_at,expires_at FROM sessions "
        "WHERE user_id=%s AND expires_at>statement_timestamp() "
        "ORDER BY last_seen_at DESC,created_at DESC",
        (user_id,),
    ).fetchall()
    return [
        {
            "id": str(row["id"]),
            "created_at": row["created_at"],
            "last_seen_at": row["last_seen_at"],
            "expires_at": row["expires_at"],
            "current": bool(current_digest and hmac.compare_digest(row["token"], current_digest)),
        }
        for row in rows
    ]


def revoke_session_by_id(conn, user_id: str, session_id: str) -> dict:
    """Delete only a session that belongs to the authenticated user.

    Returns the deleted token digest so the route can determine whether the browser just revoked
    its own session, without exposing that digest to templates or clients.
    """
    row = conn.execute(
        "DELETE FROM sessions WHERE id=%s AND user_id=%s RETURNING token",
        (session_id, user_id),
    ).fetchone()
    if row is None:
        return {"revoked": False, "token_digest": None}
    from pmo_agents.security_events import record
    record(conn, 'sessions_revoked', subject_user_id=user_id, actor_user_id=user_id, affected_count=1)
    return {"revoked": True, "token_digest": row["token"]}


def revoke_other_sessions(conn, user_id: str, current_token: str) -> int:
    """End every other browser session while preserving the authenticated browser."""
    current_digest = _token_digest(current_token)
    count = conn.execute(
        "DELETE FROM sessions WHERE user_id=%s AND token<>%s",
        (user_id, current_digest),
    ).rowcount
    from pmo_agents.security_events import record
    record(conn, 'sessions_revoked', subject_user_id=user_id, actor_user_id=user_id, affected_count=count)
    return count


_PASSWORD_RESET_TTL = timedelta(hours=1)


def create_password_reset_token(conn, user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + _PASSWORD_RESET_TTL
    conn.execute(
        "INSERT INTO password_reset_tokens (token, user_id, expires_at) VALUES (%s, %s, %s)",
        (_token_digest(token), user_id, expires_at),
    )
    return token


def consume_password_reset_token(conn, token: str) -> str | None:
    """One-time-use: an atomic DELETE...RETURNING (mirrors oauth_states' own pattern) means a
    replayed link -- or two concurrent submissions of the same link -- can never both succeed.
    Returns the user_id the token was issued for, or None if it's missing/expired/already used."""
    row = conn.execute(
        "DELETE FROM password_reset_tokens WHERE token = %s AND expires_at > now() RETURNING user_id",
        (_token_digest(token),),
    ).fetchone()
    return str(row["user_id"]) if row else None


def set_session_cookie(response: Response, token: str) -> None:
    """Set the authenticated session cookie in one place so security flags cannot drift between
    current or future authentication entry points."""
    response.set_cookie(
        SESSION_COOKIE_NAME, token, httponly=True, samesite="lax",
        secure=(settings.app_env != "local"), max_age=settings.session_absolute_hours * 3600,
    )


def get_current_user(request: Request, conn=Depends(get_db)) -> dict:
    """Resolve the logged-in user from the session cookie or raise NotAuthenticatedError.

    Gamification state is intentionally no longer computed during authentication. The archived
    gamification implementation can be restored later without keeping points/levels on the active
    request path today."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        raise NotAuthenticatedError()
    row = conn.execute(
        "UPDATE sessions s SET last_seen_at = statement_timestamp() FROM users u "
        "WHERE u.id = s.user_id AND s.token = %s AND s.expires_at > statement_timestamp() "
        "AND s.created_at > statement_timestamp() - %s "
        "AND s.last_seen_at > statement_timestamp() - %s "
        "RETURNING u.id, u.email, u.is_operator, u.role_category, u.total_points, u.analytics_opt_out",
        (_token_digest(token), timedelta(hours=settings.session_absolute_hours), timedelta(minutes=settings.session_idle_minutes)),
    ).fetchone()
    if row is None:
        raise NotAuthenticatedError()
    return on_user_resolved(request, conn, dict(row))


def on_user_resolved(request: Request, conn, user: dict) -> dict:
    """Everything a page needs once its user is known; tests that swap in their own user call this
    too, so they exercise the same path."""
    request.state.user = user  # picked up by webapp/templating.py's context processor
    if "org_id" not in request.path_params:
        _set_nav_org(request, conn, user)
    # Clear legacy scope identity; the central telemetry filter also excludes user metadata.
    sentry_sdk.set_user(None)  # account identity does not belong in external crash reports
    return user


LAST_ORG_COOKIE = "ondatrace_last_org"


def _set_nav_org(request: Request, conn, user: dict) -> None:
    """On a page with no organization in its address (My Docs, calendar, email, account pages), the
    sidebar still shows an organization's menu: the one the person was last in (remembered by
    require_org_access in a cookie), else their first. Same area toggles as require_org_access, so
    the menu never offers a page the person can't open."""
    rows = conn.execute(
        "SELECT uo.org_id::text AS org_id, uo.is_owner, uo.is_admin, uo.can_access_portfolio, uo.can_access_projects "
        "FROM user_orgs uo JOIN orgs o ON o.id = uo.org_id WHERE uo.user_id = %s ORDER BY o.created_at, o.id",
        (user["id"],),
    ).fetchall()
    if not rows:
        return
    remembered = request.cookies.get(LAST_ORG_COOKIE)
    row = next((r for r in rows if r["org_id"] == remembered), rows[0])
    bypass = bool(row["is_owner"] or user.get("is_operator"))
    request.state.nav_org_id = row["org_id"]
    request.state.nav_membership = {
        "is_owner": row["is_owner"],
        "is_admin": row["is_admin"],
        "can_access_portfolio": bypass or row["can_access_portfolio"],
        "can_access_projects": bypass or row["can_access_projects"],
        "addons": _org_addons(conn, row["org_id"]),
    }
    request.state.nav_plan = plan_for(conn, row["org_id"])
    request.state.nav_org_count = len(rows)


def _org_addons(conn, org_id) -> list[str]:
    """The paid add-ons (pilot_scope.ADDONS) this organization has, so pages can show their links."""
    from pmo_agents.pilot_scope import ADDONS
    rows = conn.execute(
        "SELECT agent_name FROM org_entitlements WHERE org_id = %s AND enabled AND agent_name = ANY(%s)",
        (str(org_id), sorted(ADDONS)),
    ).fetchall()
    return sorted(r["agent_name"] for r in rows)


def require_not_free_only(conn, user_id) -> None:
    """Pages about the person's own mail, calendar or docs connections are not on the free plan: their Claude
    reads those. Raises NotOnFreePlan when every organization the person belongs to is on the free plan."""
    if user_is_free_only(conn, user_id):
        raise NotOnFreePlan(first_org_of(conn, user_id))


def shortcut_single_org_destination(conn, user_id: str, destination: str) -> str:
    """A user in exactly one org skips the org picker entirely and lands straight on that org's
    Today page -- per the user's own long-standing "when I log in it should just go to the Today
    sub tab" request, reconciled with the real multi-org support this app has since grown (roles,
    per-org billing): a user in 2+ orgs still needs the picker to choose one, so this only ever
    fires when `destination` is the bare, no-specific-next-given default of "/orgs" -- an explicit
    deep link (a real `next` value) is never overridden."""
    if destination != "/orgs":
        return destination
    rows = conn.execute("SELECT org_id FROM user_orgs WHERE user_id = %s", (user_id,)).fetchall()
    if len(rows) == 1:
        return f"/orgs/{rows[0]['org_id']}/today"
    return destination


def resolve_post_login_destination(conn, user_id: str, destination: str) -> str:
    """Checked once immediately after authentication succeeds -- never a dependency layered onto
    every request -- so it fires exactly once after login and never
    re-prompts on a later page load. Deliberately NOT modeled on TermsNotAcceptedError's hard-gate
    shape: getting_started.html already states this app's philosophy of never forcing a sequence,
    and a dependency-based gate would touch every one of the other webapp tests via the client
    fixture's get_current_user override, for no real benefit here."""
    row = conn.execute(
        "SELECT u.role_category, EXISTS (SELECT 1 FROM user_orgs uo JOIN orgs o ON o.id = uo.org_id "
        "WHERE uo.user_id = u.id AND o.is_pilot) AS in_pilot FROM users u WHERE u.id = %s",
        (user_id,),
    ).fetchone()
    # A pilot organization asks its own, required question instead (pmo_agents/pilot_setup.py).
    asked_by_pilot = settings.pilot_setup and row is not None and row["in_pilot"]
    # A free (Lite) account is one person: the role question is for teams (assessment L14, 2026-11-15).
    if row is not None and row["role_category"] is None and not asked_by_pilot and not user_is_free_only(conn, user_id):
        return f"/onboarding/role?next={quote(destination)}"
    return shortcut_single_org_destination(conn, user_id, destination)


def has_accepted_current_terms(conn, user_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM user_consents WHERE user_id = %s AND terms_version = %s",
        (user_id, TERMS_VERSION),
    ).fetchone()
    return row is not None


def record_terms_acceptance(conn, user_id: str) -> None:
    conn.execute(
        "INSERT INTO user_consents (user_id, terms_version) VALUES (%s, %s) "
        "ON CONFLICT (user_id, terms_version) DO NOTHING",
        (user_id, TERMS_VERSION),
    )


def require_terms_accepted(
    request: Request, user: dict = Depends(get_current_user), conn=Depends(get_db),
) -> dict:
    """Requires get_current_user AND that user having accepted the current TERMS_VERSION -- raises
    TermsNotAcceptedError (redirected to /terms by main.py's exception handler) otherwise. Layered
    in front of require_org_access below so every org-scoped route gets this for free.

    With settings.require_mfa on, it also requires two-factor login (TwoFactorSetupRequired, sent to
    /account/security). The account pages themselves use get_current_user, so setup stays reachable."""
    if not has_accepted_current_terms(conn, user["id"]):
        raise TermsNotAcceptedError()
    if mfa_required_for(conn, user):
        from webapp import two_factor
        if not two_factor.is_enabled(conn, str(user["id"])):
            raise TwoFactorSetupRequired(request.url.path)
    return user


def mfa_required_for(conn, user: dict) -> bool:
    """Whether this person must use two-factor login. With settings.require_mfa on, everyone must, except an
    address named in settings.mfa_exempt_emails that holds no authority: not an operator, and not an Owner or
    Admin of any organization. The exemption is for a directory reviewer's test login (config.py).

    Free Lite accounts are recommended, not required, to use it (owner decision 2026-11-29): the first Lite
    signup gave up at the forced setup screen. Only someone whose every organization is on Lite skips it;
    operators and anyone on a team, paid or pilot organization still must."""
    if not settings.require_mfa:
        return False
    if not user.get("is_operator") and _lite_only(conn, user["id"]):
        return False
    exempt = {address.strip().lower() for address in settings.mfa_exempt_emails.split(",") if address.strip()}
    if (user.get("email") or "").strip().lower() not in exempt:
        return True
    if user.get("is_operator"):
        return True
    return conn.execute(
        "SELECT 1 FROM user_orgs WHERE user_id = %s AND (is_owner OR is_admin) LIMIT 1", (user["id"],),
    ).fetchone() is not None


def _lite_only(conn, user_id) -> bool:
    """True when the person belongs to at least one organization and every one of them is on the free Lite plan."""
    row = conn.execute(
        "SELECT count(*) AS n, count(*) FILTER (WHERE p.plan = 'free_individual') AS lite "
        "FROM user_orgs uo LEFT JOIN org_account_plans p ON p.org_id = uo.org_id WHERE uo.user_id = %s",
        (user_id,),
    ).fetchone()
    return row["n"] > 0 and row["n"] == row["lite"]


def _require_privileged_mfa(conn, user: dict) -> None:
    """Deployment-controlled MFA requirement for privileged administration only.

    This checks enrollment because every enabled-TOTP login already performs the second factor
    before a browser session is issued. Enabling MFA also rotates existing sessions (auth route),
    so an older password-only session cannot inherit privileged assurance after enrollment.
    """
    if not settings.require_privileged_mfa:
        return
    from webapp import two_factor
    if not two_factor.is_enabled(conn, str(user["id"])):
        raise HTTPException(
            status_code=403,
            detail="Two-factor login is required for privileged administration.",
        )


def require_operator(
    user: dict = Depends(require_terms_accepted), conn=Depends(get_db),
) -> dict:
    """Site-wide operator gate, optionally requiring deployment-enforced MFA."""
    if not user.get("is_operator"):
        raise HTTPException(status_code=403, detail="Operator access required.")
    _require_privileged_mfa(conn, user)
    return user


def require_org_access(
    org_id: str, request: Request, user: dict = Depends(require_terms_accepted), conn=Depends(get_db),
) -> dict:
    """The single reusable dependency every /orgs/{org_id}/... route takes: authenticates and
    requires terms acceptance (via require_terms_accepted, redirecting if either is missing) AND
    403s if the user isn't scoped to this org_id -- a genuinely different failure than "not logged
    in"/"terms not accepted" (mirrors entitlements.py's own fail-closed-raise convention for
    org-scoped access), so 403, not a redirect.

    Also enforces the two per-member area toggles (can_access_portfolio/can_access_projects) by
    inspecting the request's own URL path -- checked HERE, in the one dependency every org-scoped
    route already takes, rather than in each of the dozen-plus route files under /portfolio and
    /projects: a plain URL-prefix match catches every current and future sub-route under either
    area automatically, with zero per-route changes needed. An Owner always bypasses both
    toggles. Operator accounts are refused outright (see the privacy boundary in AGENTS.md).

    This stays the one public seam every route depends on -- an architecture-review deepening
    (2026-09-15) moved the billing gate and header-context computation out to
    webapp/org_access.py as plain, directly-testable functions, but every route's own
    `Depends(require_org_access)` is unchanged: nothing here varies by caller, so there was no
    real seam to split at the FastAPI-dependency level, only at the implementation level."""
    row = conn.execute(
        "SELECT is_owner, is_admin, can_access_portfolio, can_access_projects FROM user_orgs "
        "WHERE user_id = %s AND org_id = %s", (user["id"], org_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=403, detail="You do not have access to this organization.")
    # Founder and operator privacy boundary (AGENTS.md): an operator account never enters a team's
    # workspace, even with a membership. Operators work in the admin dashboard; their own team work
    # uses a separate, non-operator account.
    if user.get("is_operator"):
        raise HTTPException(
            status_code=403,
            detail="Operator accounts can't open a team's workspace. Sign in with your everyday account.",
        )

    is_operator = False
    if not row["is_owner"] and not is_operator:
        path = request.url.path
        if path.startswith(f"/orgs/{org_id}/portfolio") and not row["can_access_portfolio"]:
            raise HTTPException(status_code=403, detail="You do not have access to Portfolio for this organization.")
        if path.startswith(f"/orgs/{org_id}/projects") and not row["can_access_projects"]:
            raise HTTPException(status_code=403, detail="You do not have access to Projects for this organization.")
        # Industry watch names projects and what's happening to them, so it follows the Projects
        # toggle too (decided 2026-09-29).
        if path.startswith(f"/orgs/{org_id}/industry") and not row["can_access_projects"]:
            raise HTTPException(status_code=403, detail="You do not have access to Industry watch for this organization.")

    # Surfaced to every org-scoped template via _inject_org_membership (webapp/templating.py), and
    # to require_org_owner below -- is_owner is the real user_orgs row (never blended with
    # is_operator: an operator peeking into an org they aren't actually a member of never gets
    # this far at all, since `row is None` above already 403'd them, so there's no ambiguous case
    # to resolve here). The two can_access_* fields ARE resolved through the exact same
    # owner-or-operator-or-toggle condition enforced above -- the single source of truth
    # compute_header_context (webapp/org_access.py) also reads, rather than re-deriving its own
    # copy of this same condition (that duplication was a real, shipped bug -- see its docstring).
    can_access_projects = row["is_owner"] or is_operator or row["can_access_projects"]
    request.state.remember_org = str(org_id)  # webapp/main.py keeps it in a cookie for the sidebar
    # The sidebar's "All organizations" link (base.html) needs this on org pages too, not only on pages
    # _set_nav_org handles; without it someone in 2+ organizations had no way back to the picker.
    request.state.nav_org_count = conn.execute(
        "SELECT count(*) AS n FROM user_orgs WHERE user_id = %s", (user["id"],)
    ).fetchone()["n"]
    plan = plan_for(conn, org_id)
    request.state.plan = plan
    request.state.org_membership = {
        "is_owner": row["is_owner"],
        "is_admin": row["is_admin"],
        "can_access_portfolio": row["is_owner"] or is_operator or row["can_access_portfolio"],
        "can_access_projects": can_access_projects,
        "addons": _org_addons(conn, org_id),
    }
    if not is_operator and (moved := plan.moved_to(request.url.path)):
        raise NotOnFreePlan(str(org_id), moved)
    if not is_operator and not plan.page_open(request.url.path):
        raise NotOnFreePlan(str(org_id))   # after the plan is set, so the page draws the free plan's menu

    request.state.billing_warning = check_billing_gate(conn, org_id, request.url.path, is_operator)
    # A pilot organization asks each person what they do there, and its Owner for its sources, first
    # (pmo_agents/pilot_setup.py). Operators looking in aren't asked.
    setup = SETUP_PATH.format(org_id=org_id)
    if not is_operator and not request.url.path.startswith(setup):
        step = setup_step(conn, org_id, str(user["id"]), is_owner=bool(row["is_owner"]))
        if step:
            raise PilotSetupRequired(setup, request.url.path)
    # What Today shows this person (their projects, or the whole portfolio), and the left menu's
    # count beside Today, on every org page, over the same items.
    today_scope = resolve_today_scope(
        conn, org_id, str(user["id"]),
        is_owner=bool(row["is_owner"] or is_operator),
        can_access_portfolio=bool(request.state.org_membership["can_access_portfolio"]),
    )
    request.state.today_scope = today_scope
    request.state.attention_count = attention_view(request, conn, org_id, user).count(
        today_scope["project_ids"], per_source=shows_per_source(today_scope))

    header_context = compute_header_context(conn, org_id, can_access_projects)
    request.state.header_skyline = header_context["header_skyline"]
    request.state.header_skyline_overflow = header_context["header_skyline_overflow"]

    return user


def require_org_admin(
    org_id: str, request: Request, user: dict = Depends(require_org_access), conn=Depends(get_db),
) -> dict:
    """Require scoped organization administration without granting Owner-only authority. Member
    administration is privileged, so it carries the same deployment-enforced MFA requirement as
    Owner and operator actions (the org-admin and healthcare-security branches, reconciled)."""
    if user.get("is_operator"):
        _require_privileged_mfa(conn, user)
        return user
    membership = request.state.org_membership
    if not (membership["is_owner"] or membership["is_admin"]):
        raise HTTPException(status_code=403, detail="Organization Admin access required.")
    _require_privileged_mfa(conn, user)
    return user


def require_org_owner(
    org_id: str, request: Request, user: dict = Depends(require_org_access), conn=Depends(get_db),
) -> dict:
    """Chains through require_org_access exactly like require_operator chains through
    require_terms_accepted -- membership + terms + the area toggles above are already guaranteed
    by the time this runs. A site-wide operator (Phase 44) also passes, for support/admin
    purposes -- a deliberate, small allowance, not a bypass of the real per-org check for
    everyone else. Used to gate genuinely admin/account-level actions: billing, org membership
    management, and the org-level ("signal") Slack connector -- never ordinary project/portfolio
    work, which stays require_org_access (now itself toggle-aware, see above).

    Reads request.state.org_membership (stashed by require_org_access, which already ran as this
    function's own Depends()) instead of re-querying is_owner itself -- an architecture-review
    fix (2026-09-15): the two used to independently query the same fact."""
    if user.get("is_operator"):
        _require_privileged_mfa(conn, user)
        return user
    if not request.state.org_membership["is_owner"]:
        raise HTTPException(status_code=403, detail="Only this org's Owner can do that.")
    _require_privileged_mfa(conn, user)
    return user

