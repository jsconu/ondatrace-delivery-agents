"""Self-service sign-up (Accounts PRD, SIGN-01 to SIGN-04), off unless settings.signup_enabled.

/signup creates a person, their team (they become its Owner) and a signed-in session. The next page
offers the paid add-ons next to the AI agent ("frequently bought together"), then Stripe Checkout
starts the free trial. Access is granted only by the Stripe webhook (webapp/routes/billing.py), never
by these pages. /orgs/{org_id}/welcome is where a new team lands afterwards.
"""

from __future__ import annotations

import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents.billing import plans as billing_plans
from pmo_agents.billing.lite_policy import DEFAULT_LITE_LIMITS, limits_for
from pmo_agents.billing.upgrade_offer import PROJECTS, offer_for
from pmo_agents.billing.stripe_client import StripeClient
from pmo_agents.config import settings
from pmo_agents.notifications.welcome import send_welcome
from pmo_agents.plan import plan_for
from pmo_agents.security_events import record as record_security_event
from webapp import queries
from webapp.auth import (
    _token_digest, create_session, get_current_user, hash_password, record_terms_acceptance,
    require_org_access, require_org_owner, set_session_cookie,
)
from webapp.deps import get_db, get_email_sender, get_stripe_client, public_base_url
from webapp.rate_limit import login_rate_limit
from webapp.routes.site_visits import record_request as count_step
from webapp.templating import templates

router = APIRouter()

MIN_PASSWORD_LENGTH = 12
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


VERIFY_TTL = timedelta(hours=24)


def _require_signup_open() -> None:
    if not (settings.signup_enabled or settings.signup_lite_enabled):
        raise HTTPException(status_code=404)


# --- Email verification ---------------------------------------------------------------------
# A new person confirms their address before their team's trial can start, so nobody can start a
# trial in someone else's name. Links are one-time, stored as a digest (like password resets) and
# carry the token in the URL fragment, which never reaches the server's logs. The emailed page asks
# for one click, so a mail scanner opening the link can't use it up.

def email_verified(conn, user_id) -> bool:
    row = conn.execute("SELECT email_verified_at FROM users WHERE id = %s", (str(user_id),)).fetchone()
    return row is not None and row["email_verified_at"] is not None


def _send_verification(conn, request: Request, user_id: str, email: str, email_sender) -> bool:
    token = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO email_verification_tokens (token, user_id, expires_at) VALUES (%s, %s, %s)",
        (_token_digest(token), user_id, datetime.now(timezone.utc) + VERIFY_TTL),
    )
    link = f"{public_base_url(request)}/verify-email#token={token}"
    sent = email_sender.send(
        [email], "Confirm your email for Ondatrace",
        ("Welcome to Ondatrace. Confirm your email to activate your free Ondatrace Lite beta account:\n\n"
         if settings.signup_lite_enabled else
         "Welcome to Ondatrace. Confirm your email to start your team's free trial:\n\n")
        + f"{link}\n\n"
        "This link works once and expires in 24 hours. If you didn't sign up, ignore this email.",
    )
    return sent is not False  # the email sender protocol returns None when it has no result to report


def _consume_verification(conn, token: str) -> tuple[str, str | None] | None:
    """(user id, email if this is the first confirmation) for a live token, else None."""
    row = conn.execute(
        "DELETE FROM email_verification_tokens WHERE token = %s AND expires_at > now() RETURNING user_id",
        (_token_digest(token),),
    ).fetchone()
    if row is None:
        return None
    first = conn.execute(
        "UPDATE users SET email_verified_at = now() WHERE id = %s AND email_verified_at IS NULL RETURNING email",
        (row["user_id"],),
    ).fetchone()
    conn.execute("DELETE FROM email_verification_tokens WHERE user_id = %s", (row["user_id"],))
    return str(row["user_id"]), (first["email"] if first else None)


def _post_verify_destination(conn, org_id: str | None) -> str:
    if not org_id:
        return "/orgs"
    org = queries.get_org(conn, org_id)
    # Activating Lite is only for a new unbilled org, never a pilot or
    # an existing customer returning from email verification.
    if org and (org["billing_exempt"] or org["stripe_customer_id"] or org["stripe_subscription_id"]):
        return f"/orgs/{org_id}/welcome"
    from pmo_agents.billing.lite_store import account_plan
    if account_plan(conn, org_id) is not None:
        return f"/orgs/{org_id}/welcome"
    if settings.signup_lite_enabled:
        # Confirming the email is the activation: the person ticked the paid-Claude box and accepted the
        # terms at signup, so there is no second step before naming the project (assessment B1, 2026-11-15).
        from pmo_agents.billing.lite_store import create_lite_plan
        if create_lite_plan(conn, org_id):
            # Claude first: it suggests the project from the person's tools and sets it up (create_project).
            # Without assistant access there is no Claude to ask, so the person names the project by hand.
            return f"/orgs/{org_id}/welcome" if settings.mcp_lite_access_enabled else f"/orgs/{org_id}/lite/projects/new"
        return f"/orgs/{org_id}/lite/start"
    return f"/orgs/{org_id}/billing/start"


def _first_owned_org(conn, user_id) -> str | None:
    row = conn.execute(
        "SELECT org_id FROM user_orgs WHERE user_id = %s AND is_owner ORDER BY created_at LIMIT 1",
        (str(user_id),),
    ).fetchone()
    return str(row["org_id"]) if row else None


@router.get("/signup/check-email")
def check_email(request: Request, sent: str | None = None, user=Depends(get_current_user), conn=Depends(get_db)):
    if email_verified(conn, user["id"]):
        org_id = _first_owned_org(conn, user["id"])
        return RedirectResponse(url=_post_verify_destination(conn, org_id), status_code=303)
    return templates.TemplateResponse(
        request, "signup_check_email.html", {"email": user["email"], "sent": sent},
        headers={"Cache-Control": "no-store"},
    )


@router.post("/signup/resend-verification")
def resend_verification(
    request: Request, user=Depends(get_current_user), conn=Depends(get_db),
    email_sender=Depends(get_email_sender), _rate_limit=Depends(login_rate_limit),
):
    if email_verified(conn, user["id"]):
        return RedirectResponse(url="/signup/check-email", status_code=303)
    ok = _send_verification(conn, request, str(user["id"]), user["email"], email_sender)
    return RedirectResponse(url=f"/signup/check-email?sent={'yes' if ok else 'no'}", status_code=303)


@router.get("/verify-email")
def verify_email_form(request: Request, error: str | None = None):
    return templates.TemplateResponse(request, "verify_email.html", {"error": error},
                                      headers={"Cache-Control": "no-store"})


@router.post("/verify-email")
def verify_email_submit(request: Request, token: str = Form(""), conn=Depends(get_db),
                        email_sender=Depends(get_email_sender), _rate_limit=Depends(login_rate_limit)):
    consumed = _consume_verification(conn, token) if token else None
    if consumed is None:
        err = quote("This link has expired or was already used. Sign in and send a new one.")
        return RedirectResponse(url=f"/verify-email?error={err}", status_code=303)
    user_id, first_email = consumed
    count_step(conn, request, event="email_verified", path="/verify-email")
    if first_email and settings.signup_lite_enabled:
        conn.commit()  # the account is confirmed whether or not the welcome goes out
        send_welcome(email_sender, first_email)
    org_id = _first_owned_org(conn, user_id)
    return RedirectResponse(url=_post_verify_destination(conn, org_id), status_code=303)


def _form(request: Request, error: str | None = None, email: str = "", team_name: str = "", status: int = 200):
    return templates.TemplateResponse(
        request, "signup.html",
        {"error": error, "email": email, "team_name": team_name, "trial_days": settings.signup_trial_days, "lite_signup": settings.signup_lite_enabled,
         "min_password_length": MIN_PASSWORD_LENGTH},
        status_code=status,
    )


@router.get("/signup")
def signup_form(request: Request):
    _require_signup_open()
    return _form(request)


@router.post("/signup")
def signup_submit(
    request: Request, email: str = Form(""), password: str = Form(""), team_name: str = Form(""),
    accept_terms: str | None = Form(None), accept_privacy: str | None = Form(None), paid_claude: str | None = Form(None),
    conn=Depends(get_db), _rate_limit=Depends(login_rate_limit),
    email_sender=Depends(get_email_sender),
):
    _require_signup_open()
    # Each step is counted without cookies for the signup funnel (webapp/routes/site_visits.py): only which
    # check failed, never what was typed.
    count_step(conn, request, event="signup_submit", path="/signup")

    def failed(kind: str, message: str):
        count_step(conn, request, event="signup_error", path="/signup", detail=kind)
        return _form(request, message, email, team_name, 400)

    email, team_name = email.strip(), team_name.strip()
    if not _EMAIL.match(email) or len(email) > 254:
        return failed("email", "Enter a valid work email.")
    if len(password) < MIN_PASSWORD_LENGTH:
        return failed("password", f"Use a password of at least {MIN_PASSWORD_LENGTH} characters.")
    if not team_name or len(team_name) > 100:
        return failed("name", "Enter a workspace name (up to 100 characters)." if settings.signup_lite_enabled
                      else "Enter your team's name (up to 100 characters).")
    if accept_terms != "yes":
        return failed("terms", "Accept the terms of service to continue.")
    if accept_privacy != "yes":
        return failed("privacy", "Tick the privacy notice box to continue.")
    # The free account runs on the person's own Claude. A paid Claude plan works best, but Ondatrace can't check
    # the plan and doesn't block anyone for not having one (owner decision 2026-11-15): the box is only a hint,
    # and the welcome and setup pages say it works better on a paid plan.
    if queries.get_user_by_email(conn, email) is not None:
        # The same answer whether or not we know the address, so the page reveals no accounts.
        return failed("exists", "We couldn't create an account with that email. If you already have "
                      "one, sign in instead.")

    org_id = queries.create_org(conn, team_name)
    user = queries.create_user(conn, email, hash_password(password), [org_id])
    user_id = user["user_id"]
    record_terms_acceptance(conn, user_id)
    from pmo_agents.worker.limits import set_limits
    # A new Lite-capable signup begins with zero model allowance. A paid
    # Checkout webhook grants its actual budget; the free tier never gets one.
    set_limits(conn, org_id, monthly_budget_usd=(0 if settings.signup_lite_enabled
                                                 else settings.signup_monthly_ai_budget_usd))
    record_security_event(conn, "sign_in_succeeded", subject_user_id=user_id, actor_user_id=user_id)

    count_step(conn, request, event="signup_created", path="/signup")
    sent = _send_verification(conn, request, user_id, email, email_sender)
    token = create_session(conn, user_id)
    conn.commit()  # the session must be visible before the browser follows the redirect
    response = RedirectResponse(url=f"/signup/check-email?sent={'yes' if sent else 'no'}", status_code=303)
    set_session_cookie(response, token)
    return response



@router.get("/orgs/{org_id}/lite/start")
def lite_start_form(
    org_id: str, request: Request, user=Depends(require_org_owner), conn=Depends(get_db),
):
    if not settings.signup_lite_enabled:
        raise HTTPException(status_code=404)
    if not email_verified(conn, user["id"]):
        return RedirectResponse(url="/signup/check-email", status_code=303)
    from pmo_agents.billing.lite_store import account_plan
    from pmo_agents.billing.lite_policy import AccountPlan
    if account_plan(conn, org_id) == AccountPlan.LITE:
        return RedirectResponse(url=f"/orgs/{org_id}/welcome", status_code=303)
    org = queries.get_org(conn, org_id)
    if org is None or org["billing_exempt"] or org["stripe_subscription_id"]:
        raise HTTPException(status_code=409, detail="This account already has a billing arrangement.")
    return templates.TemplateResponse(
        request, "signup_lite_start.html",
        {"org_id": org_id, "paid_available": settings.signup_enabled and (bool(billing_plans.tiers_on_sale()) or billing_plans.solo_on_sale()),
         "lite": DEFAULT_LITE_LIMITS, "lite_host_available": settings.mcp_lite_access_enabled,
         "solo_available": billing_plans.solo_on_sale(), "solo_price": billing_plans.SOLO_MONTHLY_USD,
         "team_prices_available": bool(billing_plans.tiers_on_sale())}
    )


@router.post("/orgs/{org_id}/lite/start")
def lite_start_submit(
    org_id: str, user=Depends(require_org_owner), conn=Depends(get_db),
):
    if not settings.signup_lite_enabled:
        raise HTTPException(status_code=404)
    if not email_verified(conn, user["id"]):
        return RedirectResponse(url="/signup/check-email", status_code=303)
    from pmo_agents.billing.lite_store import create_lite_plan, account_plan
    from pmo_agents.billing.lite_policy import AccountPlan
    if account_plan(conn, org_id) == AccountPlan.LITE:
        return RedirectResponse(url=f"/orgs/{org_id}/welcome", status_code=303)
    if not create_lite_plan(conn, org_id):
        raise HTTPException(status_code=409, detail="Lite cannot be activated for this account.")
    return RedirectResponse(url=f"/orgs/{org_id}/welcome", status_code=303)


@router.get("/orgs/{org_id}/lite/projects/new")
def lite_project_form(
    org_id: str, request: Request, error: str | None = None,
    user=Depends(require_org_owner), conn=Depends(get_db),
):
    from pmo_agents.billing.lite_store import account_plan
    from pmo_agents.billing.lite_policy import AccountPlan
    plan_kind = account_plan(conn, org_id)
    if plan_kind not in (AccountPlan.LITE, AccountPlan.SOLO):
        raise HTTPException(status_code=404)
    limits = limits_for(plan_kind)
    open_projects = conn.execute(
        "SELECT count(*) AS n FROM projects WHERE org_id = %s AND status <> 'closed'", (org_id,)
    ).fetchone()["n"]
    at_limit = open_projects >= limits.max_active_projects
    return templates.TemplateResponse(
        request, "lite_project_new.html",
        # At the limit the page explains it itself, so the redirect's error isn't repeated on top.
        {"org_id": org_id, "error": None if at_limit else error, "at_limit": at_limit,
         "has_projects": _has_projects(conn, org_id), "active_projects": open_projects,
         "lite": limits, "is_solo": plan_kind == AccountPlan.SOLO,
         "offer": offer_for(conn, org_id, PROJECTS),
         "lite_host_available": settings.mcp_lite_access_enabled},
    )


@router.post("/orgs/{org_id}/lite/projects/new")
def lite_project_submit(
    org_id: str, request: Request, name: str = Form(""),
    user=Depends(require_org_owner), conn=Depends(get_db),
):
    # Manual setup is intentionally free of Ondatrace-funded LLM calls.
    from pmo_agents.billing.lite_store import account_plan, check_lite_write
    from pmo_agents.billing.lite_policy import AccountPlan, LiteCapability
    if account_plan(conn, org_id) not in (AccountPlan.LITE, AccountPlan.SOLO):
        raise HTTPException(status_code=404)
    name = name.strip()
    if not name or len(name) > 120:
        return RedirectResponse(
            url=f"/orgs/{org_id}/lite/projects/new?error={quote('Enter a project name (1–120 characters).')}",
            status_code=303,
        )
    decision = check_lite_write(conn, org_id, LiteCapability.CREATE_PROJECT)
    if decision is None or not decision.allowed:
        return RedirectResponse(
            url=f"/orgs/{org_id}/lite/projects/new?error={quote(decision.reason if decision else 'Lite project limit unavailable.')}",
            status_code=303,
        )
    project = conn.execute(
        "INSERT INTO projects (org_id, project_name, status, finalized_at) "
        "VALUES (%s, %s, 'finalized', now()) RETURNING id",
        (org_id, name),
    ).fetchone()
    return RedirectResponse(
        url=f"/orgs/{org_id}/projects/{project['id']}", status_code=303
    )


def _trial_days(org) -> int:
    """One free trial per organization. An organization that has ever had a subscription (it is
    recorded at the first completed Checkout and never cleared) pays from the first day when it
    subscribes again, so cancelling and re-subscribing cannot repeat the trial."""
    if org is None or org["stripe_subscription_id"]:
        return 0
    return settings.signup_trial_days or 0


def _price_is_as_advertised(stripe_client: StripeClient, price_id: str, usd: int) -> bool:
    """False when the Stripe Price behind a plan is not the flat monthly US-dollar amount the page shows.

    The page takes its amounts from the code and the charge takes its amount from the configured Price, so a Price
    ID left over from older pricing would advertise one amount and bill another. Such a plan is not offered and its
    checkout is not started. A failed lookup also keeps checkout unavailable until the price can be verified."""
    try:
        price = stripe_client.get_price(price_id)
    except Exception:  # noqa: BLE001 -- an unknown amount cannot be sent to checkout
        logging.getLogger(__name__).warning("Could not read Stripe price %s to check its amount", price_id)
        return False
    recurring = price.get("recurring") or {}
    matches = (price.get("unit_amount") == usd * 100 and str(price.get("currency", "")).lower() == "usd"
               and recurring.get("interval") == "month" and (recurring.get("interval_count") or 1) == 1)
    if not matches:
        logging.getLogger(__name__).error(
            "Stripe price %s is not $%s a month; the plan that uses it is not being offered", price_id, usd)
    return matches


def _sellable(stripe_client: StripeClient) -> tuple[list, bool]:
    """(team tiers, solo) that are configured and whose Stripe Price charges what the page shows."""
    tiers = [t for t in billing_plans.tiers_on_sale()
             if _price_is_as_advertised(stripe_client, billing_plans.BASE.price_id(t.key), t.monthly_usd)]
    solo = billing_plans.solo_on_sale() and _price_is_as_advertised(
        stripe_client, billing_plans.solo_price_id(), billing_plans.SOLO_MONTHLY_USD)
    return tiers, solo


@router.get("/orgs/{org_id}/billing/start")
def start_form(org_id: str, request: Request, error: str | None = None,
               user=Depends(require_org_owner), conn=Depends(get_db),
               stripe_client: StripeClient = Depends(get_stripe_client)):
    if not email_verified(conn, user["id"]):
        return RedirectResponse(url="/signup/check-email", status_code=303)
    if not billing_plans.tiers_on_sale() and not billing_plans.solo_on_sale():
        raise HTTPException(status_code=404)
    tiers, solo = _sellable(stripe_client)
    return templates.TemplateResponse(
        request, "signup_start.html",
        {"org_id": org_id, "base": billing_plans.BASE, "tiers": tiers, "solo": solo,
         "solo_price": billing_plans.SOLO_MONTHLY_USD, "error": error,
         "trial_days": _trial_days(queries.get_org(conn, org_id))},
    )


@router.post("/orgs/{org_id}/billing/start")
async def start_submit(
    org_id: str, request: Request, user=Depends(require_org_owner), conn=Depends(get_db),
    stripe_client: StripeClient = Depends(get_stripe_client),
):
    if not email_verified(conn, user["id"]):
        return RedirectResponse(url="/signup/check-email", status_code=303)
    if not billing_plans.tiers_on_sale() and not billing_plans.solo_on_sale():
        raise HTTPException(status_code=404)
    sellable_tiers, solo_sellable = _sellable(stripe_client)
    tiers = {t.key: t for t in sellable_tiers}
    org = queries.get_org(conn, org_id)
    if org["billing_exempt"]:
        return RedirectResponse(url=f"/orgs/{org_id}/welcome", status_code=303)
    if org["stripe_subscription_id"]:
        # Existing paid orgs keep their subscription. A formerly paid Lite
        # account may re-checkout only after Stripe confirms the OLD plan
        # was actually canceled; a stale database field alone is not proof.
        from pmo_agents.billing.lite_store import account_plan
        from pmo_agents.billing.lite_policy import AccountPlan
        if (account_plan(conn, org_id) != AccountPlan.LITE
                or stripe_client.get_subscription(org["stripe_subscription_id"]).get("status") != "canceled"):
            return RedirectResponse(url=f"/orgs/{org_id}/welcome", status_code=303)
    form = await request.form()
    choice = str(form.get("tier", ""))
    if choice == "solo" and solo_sellable:
        price_ids = [billing_plans.solo_price_id()]
    elif choice in tiers:
        price_ids = [billing_plans.BASE.price_id(choice)]
    else:
        err = quote("Choose a plan to continue.")
        return RedirectResponse(url=f"/orgs/{org_id}/billing/start?error={err}", status_code=303)

    root = public_base_url(request)
    try:
        customer_id = org["stripe_customer_id"]
        if customer_id is None:
            customer_id = stripe_client.create_customer(user["email"], org_id, name=org["name"])
            queries.set_org_stripe_customer(conn, org_id, customer_id)
        checkout_url = stripe_client.create_checkout_session(
            customer_id, org_id, price_ids,
            # ?checkout=done only changes the wording on the welcome page. It grants nothing.
            success_url=f"{root}/orgs/{org_id}/welcome?checkout=done",
            cancel_url=f"{root}/orgs/{org_id}/billing/start?error={quote('Checkout was cancelled. You can start again here.')}",
            trial_period_days=_trial_days(org) or None,
        )
    except HTTPException:
        raise
    except Exception:
        # Stripe unreachable or not set up (assessment B7): say so on the page instead of a 500.
        logging.getLogger(__name__).exception("Checkout could not be started for org %s", org_id)
        err = quote("We couldn't reach our payment provider. Nothing was charged. Try again in a few minutes.")
        return RedirectResponse(url=f"/orgs/{org_id}/billing/start?error={err}", status_code=303)
    return RedirectResponse(url=checkout_url, status_code=303)


def _has_projects(conn, org_id: str) -> bool:
    """True when the account already has a project record, e.g. after a downgrade from Team."""
    return conn.execute("SELECT 1 FROM projects WHERE org_id = %s AND status <> 'draft' LIMIT 1",
                        (org_id,)).fetchone() is not None


@router.get("/orgs/{org_id}/welcome")
def welcome(org_id: str, request: Request, user=Depends(require_org_access), conn=Depends(get_db)):
    org = queries.get_org(conn, org_id)
    has_agent = conn.execute(
        "SELECT 1 FROM org_entitlements WHERE org_id = %s AND enabled AND agent_name = ANY(%s) LIMIT 1",
        (org_id, sorted(billing_plans.CORE_AGENTS)),
    ).fetchone() is not None
    is_lite = plan_for(conn, org_id).is_free
    is_solo = plan_for(conn, org_id).is_solo
    active_projects = (conn.execute(
        "SELECT count(*) AS n FROM projects WHERE org_id = %s AND status <> 'closed'", (org_id,),
    ).fetchone()["n"] if is_lite else 0)
    from pmo_agents.mcp_rollout import org_allowed
    is_owner = bool(request.state.org_membership["is_owner"])
    show_claude_setup = (is_lite and is_owner and settings.mcp_lite_access_enabled
                         and email_verified(conn, user["id"])
                         and org_allowed(conn, org_id, str(user["id"])))
    return templates.TemplateResponse(
        request, "welcome.html",
        {"org_id": org_id, "org_name": org["name"], "has_agent": has_agent,
         "started_checkout": bool(org["stripe_subscription_id"] or org["stripe_customer_id"]),
         "is_owner": is_owner,
         "is_lite": is_lite, "is_solo": is_solo, "active_projects": active_projects,
         "lite": limits_for(plan_for(conn, org_id).kind),
         "offer": (offer_for(conn, org_id, PROJECTS, is_owner=is_owner) if is_lite and not is_solo else None),
         "lite_host_available": show_claude_setup,
         "lite_mcp_url": f"{public_base_url(request)}/mcp" if show_claude_setup else None,
         "has_projects": _has_projects(conn, org_id),
         # Back from Stripe Checkout. Wording only: the plan itself comes from the webhook.
         "back_from_checkout": request.query_params.get("checkout") == "done"},
        headers={"Cache-Control": "no-store"},
    )
