from __future__ import annotations

import hashlib
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from pmo_agents.config import settings
from pmo_agents.security_events import record as record_security_event, recent_for_user
from webapp import queries, two_factor
from webapp.auth import (
    mfa_required_for,
    SESSION_COOKIE_NAME,
    consume_password_reset_token,
    create_password_reset_token,
    create_session,
    delete_all_sessions_for_user,
    delete_session,
    get_current_user,
    hash_password,
    list_sessions_for_user,
    resolve_post_login_destination,
    revoke_other_sessions,
    revoke_session_by_id,
    set_session_cookie,
    verify_password,
)
from webapp.deps import get_db, get_email_sender, public_base_url
from webapp.rate_limit import login_rate_limit
from webapp.templating import templates

router = APIRouter()


def _base_url(request: Request) -> str:
    return public_base_url(request)


@router.get("/login")
def login_form(
    request: Request, error: str | None = None, message: str | None = None, next: str | None = None,
):
    return templates.TemplateResponse(
        request, "login.html",
        {"error": error, "message": message, "next": next, "signup_enabled": (settings.signup_enabled or settings.signup_lite_enabled)},
    )


@router.post("/login")
def login_submit(
    request: Request, email: str = Form(...), password: str = Form(...),
    next: str | None = Form(None), conn=Depends(get_db), _rate_limit=Depends(login_rate_limit),
):
    user = queries.get_user_by_email(conn, email)
    if user is None or not verify_password(password, user["password_hash"]):
        record_security_event(conn, 'sign_in_failed', subject_user_id=user['id'] if user else None)
        err = quote("Invalid email or password.")
        nxt = f"&next={quote(next)}" if next else ""
        return RedirectResponse(url=f"/login?error={err}{nxt}", status_code=303)

    if two_factor.is_enabled(conn, str(user["id"])):
        # Password was right; the session waits for the code from their app (webapp/two_factor.py).
        challenge = two_factor.create_challenge(conn, str(user["id"]), next)
        response = RedirectResponse(url="/login/verify", status_code=303)
        response.set_cookie(
            _CHALLENGE_COOKIE, challenge, httponly=True, samesite="lax",
            secure=(settings.app_env != "local"), max_age=int(two_factor.CHALLENGE_TTL.total_seconds()),
        )
        return response
    return _signed_in(conn, str(user["id"]), next)


_CHALLENGE_COOKIE = "login_challenge"


def _signed_in(conn, user_id: str, next: str | None) -> RedirectResponse:
    token = create_session(conn, user_id)
    record_security_event(conn, 'sign_in_succeeded', subject_user_id=user_id, actor_user_id=user_id)
    destination = resolve_post_login_destination(conn, user_id, next or "/orgs")
    # The redirect target authenticates from a separate request/pooled connection. A yield-based
    # FastAPI dependency may not run its commit finalizer until after the response has started, so
    # make the newly issued session visible before the browser can follow this 303. Without this,
    # real browsers can intermittently land back on /login even though the password was accepted.
    conn.commit()
    response = RedirectResponse(url=destination, status_code=303)
    set_session_cookie(response, token)
    response.delete_cookie(_CHALLENGE_COOKIE)
    return response


@router.get("/login/verify")
def login_verify_form(
    request: Request, error: str | None = None, message: str | None = None,
    email_sender=Depends(get_email_sender),
):
    if not request.cookies.get(_CHALLENGE_COOKIE):
        return RedirectResponse(url="/login", status_code=303)
    return templates.TemplateResponse(request, "login_verify.html", {
        "error": error, "message": message,
        # The email backup only shows when this deployment can actually send mail.
        "email_codes": bool(getattr(email_sender, "configured", False)),
    })


@router.post("/login/verify/email")
def login_verify_email(
    request: Request, conn=Depends(get_db), email_sender=Depends(get_email_sender),
    _rate_limit=Depends(login_rate_limit),
):
    """Email a one-time code as a backup to the authenticator app (webapp/two_factor.py)."""
    token = request.cookies.get(_CHALLENGE_COOKIE)
    address = two_factor.challenge_email(conn, token)
    if address is None:
        err = quote("That sign-in expired. Please log in again.")
        response = RedirectResponse(url=f"/login?error={err}", status_code=303)
        response.delete_cookie(_CHALLENGE_COOKIE)
        return response
    if not getattr(email_sender, "configured", False):
        err = quote("Email codes aren't available right now. Use your app or a recovery code.")
        return RedirectResponse(url=f"/login/verify?error={err}", status_code=303)
    sent = email_sender.send(
        [address],
        "Your Ondatrace sign-in code",
        f"Your Ondatrace sign-in code is {two_factor.email_code(token)}\n\n"
        "It works for the next few minutes. If you didn't just try to sign in, change your "
        "password: someone else knows it.",
    )
    if sent is False:
        err = quote("We couldn't send the email just now. Use your app or a recovery code.")
        return RedirectResponse(url=f"/login/verify?error={err}", status_code=303)
    msg = quote(f"We emailed a code to {address}. It can take a minute to arrive.")
    return RedirectResponse(url=f"/login/verify?message={msg}", status_code=303)


@router.post("/login/verify")
def login_verify_submit(
    request: Request, code: str = Form(...), conn=Depends(get_db), _rate_limit=Depends(login_rate_limit),
):
    user_id, next_path, still_open = two_factor.complete_challenge(conn, request.cookies.get(_CHALLENGE_COOKIE), code)
    if user_id:
        return _signed_in(conn, user_id, next_path)
    record_security_event(conn, 'mfa_failed')  # no identity inferred from an unsuccessful challenge
    if still_open:
        err = quote("That code didn't work. Check your app or email and try again.")
        return RedirectResponse(url=f"/login/verify?error={err}", status_code=303)
    err = quote("That sign-in expired or had too many wrong codes. Please log in again.")
    response = RedirectResponse(url=f"/login?error={err}", status_code=303)
    response.delete_cookie(_CHALLENGE_COOKIE)
    return response


@router.post("/logout")
def logout(request: Request, conn=Depends(get_db)):
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if token:
        delete_session(conn, token)
    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE_NAME)
    return response


# --- Forgot / reset password ----------------------------------------------------------------

@router.get("/forgot-password")
def forgot_password_form(request: Request, message: str | None = None):
    return templates.TemplateResponse(request, "forgot_password.html", {"message": message})


@router.post("/forgot-password")
def forgot_password_submit(
    request: Request, email: str = Form(...), conn=Depends(get_db),
    email_sender=Depends(get_email_sender), _rate_limit=Depends(login_rate_limit),
):
    if not getattr(email_sender, "configured", False):
        msg = quote(
            "Password reset email is not configured for this pilot deployment. "
            "Contact your Ondatrace pilot administrator for a reset."
        )
        return RedirectResponse(url=f"/forgot-password?message={msg}", status_code=303)

    user = queries.get_user_by_email(conn, email)
    if user is not None:
        token = create_password_reset_token(conn, user["id"])
        # Keep the bearer secret in the URL fragment. Browsers do not send fragments in the
        # HTTP request, so reverse proxies/access logs never receive the reset token.
        reset_url = f"{_base_url(request)}/reset-password#token={token}"
        email_sender.send(
            [user["email"]],
            "Reset your Ondatrace password",
            "Click the link below to reset your password. This link expires in 1 hour and can "
            f"only be used once.\n\n{reset_url}\n\n"
            "If you didn't request this, you can safely ignore this email.",
        )
        record_security_event(conn, 'password_reset_requested', subject_user_id=user['id'])
    # Same message regardless of whether the address is registered: do not disclose account existence.
    msg = quote("If an account exists for that email, a password reset link has been sent.")
    return RedirectResponse(url=f"/forgot-password?message={msg}", status_code=303)


@router.get("/reset-password")
def reset_password_form(request: Request):
    # The token arrives only in location.hash and is therefore absent from this request.
    # reset_password.html moves it into the POST form client-side and clears the fragment.
    return templates.TemplateResponse(
        request, "reset_password.html", {"token": "", "error": None},
        headers={"Referrer-Policy": "no-referrer"},
    )


@router.post("/reset-password")
def reset_password_submit(
    request: Request, token: str = Form(...), password: str = Form(...), conn=Depends(get_db),
):
    # Validate BEFORE consuming the one-time-use token -- a rejected attempt must not burn the
    # user's only reset link.
    if len(password) < 8:
        # Re-render rather than redirect: never put the bearer token back into a URL after POST.
        return templates.TemplateResponse(
            request,
            "reset_password.html",
            {"token": token, "error": "Password must be at least 8 characters."},
            status_code=400,
            headers={"Referrer-Policy": "no-referrer"},
        )

    user_id = consume_password_reset_token(conn, token)
    if user_id is None:
        err = quote("That reset link is invalid or has expired -- request a new one.")
        return RedirectResponse(url=f"/forgot-password?message={err}", status_code=303)

    queries.set_user_password(conn, user_id, hash_password(password))
    delete_all_sessions_for_user(conn, user_id)  # a possibly-compromised session shouldn't survive a reset
    record_security_event(conn, 'password_reset_completed', subject_user_id=user_id, actor_user_id=user_id)
    msg = quote("Your password has been reset. Please log in.")
    return RedirectResponse(url=f"/login?message={msg}", status_code=303)


@router.get("/account/password")
def change_password_form(
    request: Request,
    error: str | None = None,
    message: str | None = None,
    user=Depends(get_current_user),
):
    return templates.TemplateResponse(
        request,
        "account_password.html",
        {"error": error, "message": message},
    )


@router.post("/account/password")
def change_password_submit(
    request: Request,
    current_password: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
    user=Depends(get_current_user),
    conn=Depends(get_db),
):
    if len(new_password) < 12:
        err = quote("New password must be at least 12 characters.")
        return RedirectResponse(url=f"/account/password?error={err}", status_code=303)
    if new_password != confirm_password:
        err = quote("New password and confirmation do not match.")
        return RedirectResponse(url=f"/account/password?error={err}", status_code=303)

    stored = queries.get_user_by_email(conn, user["email"])
    if stored is None or not verify_password(current_password, stored["password_hash"]):
        err = quote("Current password is incorrect.")
        return RedirectResponse(url=f"/account/password?error={err}", status_code=303)

    queries.set_user_password(conn, user["id"], hash_password(new_password))
    # Rotate every session after a password change, then create one fresh session for this browser.
    delete_all_sessions_for_user(conn, user["id"])
    token = create_session(conn, user["id"])
    record_security_event(conn, 'password_changed', subject_user_id=user['id'], actor_user_id=user['id'])
    # The redirected request must see the replacement session immediately; see _signed_in.
    conn.commit()
    response = RedirectResponse(
        url="/account/password?message=" + quote("Password changed successfully."),
        status_code=303,
    )
    set_session_cookie(response, token)
    return response


# --- Two-factor login -----------------------------------------------------------------------------

def _local_path(next: str | None) -> str | None:
    """Only same-site paths, so a crafted link can't send someone elsewhere after setup."""
    if next and next.startswith("/") and not next.startswith(("//", "/\\")):
        return next
    return None


def _security_page(request: Request, conn, user: dict, **extra):
    uid = str(user["id"])
    status = two_factor.status(conn, uid)
    context = {
        "status": status,
        # settings.require_mfa: two-factor login is required for everyone (webapp/auth.py).
        "mfa_required": mfa_required_for(conn, user),
        "next": _local_path(extra.pop("next", None)),
        "error": extra.pop("error", None),
        "message": extra.pop("message", None),
        "security_history": recent_for_user(conn, uid),
        "sessions": list_sessions_for_user(conn, uid, request.cookies.get(SESSION_COOKIE_NAME)),
        **extra,
    }
    if status["pending"] and not status["enabled"] and "recovery_codes" not in extra:
        secret = two_factor.pending_secret(conn, uid)
        context |= {
            "setup_secret": secret, "setup_key": two_factor.grouped(secret),
            "setup_uri": two_factor.provisioning_uri(user["email"], secret),
            "setup_qr": two_factor.qr_svg(two_factor.provisioning_uri(user["email"], secret)),
        }
    return templates.TemplateResponse(request, "account_security.html", context)


@router.get("/account/security")
def security_view(
    request: Request, error: str | None = None, message: str | None = None, next: str | None = None,
    user=Depends(get_current_user), conn=Depends(get_db),
):
    return _security_page(request, conn, user, error=error, message=message, next=next)


@router.post("/account/security/sessions/revoke-others")
def security_revoke_other_sessions(
    request: Request,
    user=Depends(get_current_user),
    conn=Depends(get_db),
):
    current = request.cookies.get(SESSION_COOKIE_NAME)
    if not current:
        return RedirectResponse(url="/login", status_code=303)
    count = revoke_other_sessions(conn, str(user["id"]), current)
    message = "No other active sessions." if count == 0 else (
        f"Ended {count} other session" + ("" if count == 1 else "s") + "."
    )
    return RedirectResponse(url="/account/security?message=" + quote(message), status_code=303)


@router.post("/account/security/sessions/{session_id}/revoke")
def security_revoke_session(
    session_id: UUID,
    request: Request,
    user=Depends(get_current_user),
    conn=Depends(get_db),
):
    current = request.cookies.get(SESSION_COOKIE_NAME)
    result = revoke_session_by_id(conn, str(user["id"]), str(session_id))
    if not result["revoked"]:
        err = quote("That session is no longer active.")
        return RedirectResponse(url=f"/account/security?error={err}", status_code=303)
    if current and result["token_digest"] == hashlib.sha256(current.encode("utf-8")).hexdigest():
        response = RedirectResponse(url="/login?message=" + quote("That session has been ended."), status_code=303)
        response.delete_cookie(SESSION_COOKIE_NAME)
        return response
    return RedirectResponse(
        url="/account/security?message=" + quote("Session ended."),
        status_code=303,
    )


def _security_url(next: str | None, **params: str) -> str:
    query = "&".join(f"{k}={quote(v)}" for k, v in params.items())
    if _local_path(next):
        query = (query + "&" if query else "") + f"next={quote(next)}"
    return "/account/security" + ("?" + query if query else "")


@router.post("/account/security/start")
def security_start(
    next: str | None = Form(None), user=Depends(get_current_user), conn=Depends(get_db),
):
    if not two_factor.is_enabled(conn, str(user["id"])):
        two_factor.start_setup(conn, str(user["id"]))
    return RedirectResponse(url=_security_url(next), status_code=303)


@router.post("/account/security/confirm")
def security_confirm(
    request: Request, code: str = Form(...), next: str | None = Form(None),
    user=Depends(get_current_user), conn=Depends(get_db),
    _rate_limit=Depends(login_rate_limit),
):
    codes = two_factor.confirm_setup(conn, str(user["id"]), code)
    if codes is None:
        err = "That code didn't match. Check the time on your phone is set automatically, then try the newest code."
        return RedirectResponse(url=_security_url(next, error=err), status_code=303)
    # A user just proved possession of the authenticator during enrollment. Rotate every older
    # browser session now so a password-only session issued before MFA existed cannot inherit the
    # stronger privileged assurance. This browser receives one fresh post-enrollment session.
    delete_all_sessions_for_user(conn, str(user["id"]))
    token = create_session(conn, str(user["id"]))
    record_security_event(conn, 'mfa_enabled', subject_user_id=user['id'], actor_user_id=user['id'])
    conn.commit()
    response = _security_page(
        request, conn, user, recovery_codes=codes, message="Two-factor login is on.", next=next,
    )
    set_session_cookie(response, token)
    return response


def _password_ok(conn, user: dict, password: str) -> bool:
    stored = queries.get_user_by_email(conn, user["email"])
    return stored is not None and verify_password(password, stored["password_hash"])


@router.post("/account/security/disable")
def security_disable(
    password: str = Form(...), code: str = Form(...), user=Depends(get_current_user), conn=Depends(get_db),
    _rate_limit=Depends(login_rate_limit),
):
    if mfa_required_for(conn, user):
        err = quote("Two-factor login is required for this account, so it can't be turned off.")
        return RedirectResponse(url=f"/account/security?error={err}", status_code=303)
    if not _password_ok(conn, user, password) or not two_factor.verify(conn, str(user["id"]), code):
        err = quote("Your password or code wasn't right, so two-factor login is still on.")
        return RedirectResponse(url=f"/account/security?error={err}", status_code=303)
    two_factor.disable(conn, str(user["id"]))
    record_security_event(conn, 'mfa_disabled', subject_user_id=user['id'], actor_user_id=user['id'])
    return RedirectResponse(url="/account/security?message=" + quote("Two-factor login is off."), status_code=303)


@router.post("/account/security/recovery-codes")
def security_new_recovery_codes(
    request: Request, password: str = Form(...), user=Depends(get_current_user), conn=Depends(get_db),
    _rate_limit=Depends(login_rate_limit),
):
    if not two_factor.is_enabled(conn, str(user["id"])) or not _password_ok(conn, user, password):
        err = quote("Your password wasn't right, so your recovery codes haven't changed.")
        return RedirectResponse(url=f"/account/security?error={err}", status_code=303)
    codes = two_factor.regenerate_recovery_codes(conn, str(user["id"]))
    record_security_event(conn, 'mfa_recovery_codes_rotated', subject_user_id=user['id'], actor_user_id=user['id'])
    return _security_page(request, conn, user, recovery_codes=codes, message="New recovery codes made. The old ones no longer work.")

