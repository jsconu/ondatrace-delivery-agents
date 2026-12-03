"""Org membership management (Owner-only): list members, add an existing account, remove,
promote/demote Owner, and toggle each member's Portfolio/Projects area access. No self-service
invite-a-brand-new-person flow -- add_existing_user_to_org only works for an email that already
has a pmo-agents account; a genuinely new person still needs an operator to run
`python -m webapp.cli create-user` first, stated plainly on the page rather than hidden.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from pmo_agents.plan import plan_for
from pmo_agents import invitations, pilot_setup
from webapp import queries
from webapp.auth import hash_password, require_org_admin, require_org_owner
from webapp.deps import get_db, get_email_sender, public_base_url
from webapp.templating import templates

router = APIRouter()


def _base_url(request: Request) -> str:
    return public_base_url(request)


def _members_url(org_id: str, error: str | None = None) -> str:
    url = f"/orgs/{org_id}/members"
    if error:
        url += f"?error={quote(error)}"
    return url




def _members_page(request: Request, conn, org_id: str, user: dict, *, error: str | None = None,
                  invite_link: dict | None = None, invite_sent: str | None = None):
    members = queries.list_org_members(conn, org_id)
    invites = invitations.waiting(conn, org_id)
    events = queries.list_org_membership_events(conn, org_id)
    viewer_is_owner = bool(user.get("is_operator") or request.state.org_membership["is_owner"])
    owner_count = sum(1 for m in members if m["is_owner"])
    from pmo_agents.billing import plans, seats
    from pmo_agents.billing.upgrade_offer import TEAMMATES, offer_for
    from pmo_agents.billing.lite_policy import AccountPlan
    from pmo_agents.billing.lite_store import account_plan
    seat_status = seats.seat_status(conn, org_id)
    upgrade = None
    if seat_status and seat_status.next_tier:
        nxt = seat_status.next_tier.key
        upgrade = {"tier": seat_status.next_tier, "price": plans.BASE.monthly_usd[nxt]}
    return templates.TemplateResponse(
        request, "org_members.html",
        {"org_id": org_id, "active_nav": "members", "members": members, "events": events,
         "error": error, "viewer_is_owner": viewer_is_owner, "viewer_id": str(user["id"]),
         "owner_count": owner_count, "invite_link": invite_link, "role_choices": {str(m["user_id"]): pilot_setup.role_options(m) for m in members},
         "invites": invites, "invite_sent": invite_sent,
         "invite_days": invitations.LIFETIME_DAYS,
         "seats": seat_status, "upgrade": upgrade,
         "is_lite": plan_for(conn, org_id).is_free,
         "offer": (offer_for(conn, org_id, TEAMMATES, is_owner=viewer_is_owner)
                   if plan_for(conn, org_id).is_free else None)},
        headers={"Referrer-Policy": "no-referrer"},
    )


@router.get("/orgs/{org_id}/members")
def members_view(
    org_id: str, request: Request, error: str | None = None, invite_sent: str | None = None,
    user=Depends(require_org_admin), conn=Depends(get_db),
):
    # invite_sent carries the invitation's id, never the address; the address is looked up in this organization only.
    return _members_page(request, conn, org_id, user, error=error,
                         invite_sent=invitations.open_invitation_email(conn, org_id, invite_sent))


@router.post("/orgs/{org_id}/members/invite")
def invite_member_view(
    org_id: str,
    request: Request,
    email: str = Form(...),
    user=Depends(require_org_admin),
    conn=Depends(get_db),
    email_sender=Depends(get_email_sender),
):
    try:
        invite = queries.create_org_member_invite(conn, org_id, email, str(user["id"]))
    except ValueError as exc:
        return RedirectResponse(_members_url(org_id, str(exc)), status_code=303)

    # Keep the bearer secret in the URL fragment so proxies/access logs never receive it.
    invite_url = f"{_base_url(request)}/join#token={invite['token']}"
    sent = getattr(email_sender, "configured", False) and email_sender.send(
        [invite["email"]],
        "You're invited to Ondatrace",
        "You've been invited to join an Ondatrace organization. "
        f"Use this one-time link within {invitations.LIFETIME_DAYS} days to create your account:\n\n"
        f"{invite_url}\n\nIf you weren't expecting this invitation, you can ignore it.",
    )
    if sent is False:
        # No email service, or it couldn't send: show the one-time link to the person inviting, so
        # they can send it themselves. Rendered rather than redirected, so the link never lands in a
        # URL or history.
        return _members_page(request, conn, org_id, user,
                             invite_link={"email": invite["email"], "url": invite_url})
    return RedirectResponse(_members_url(org_id) + f"?invite_sent={invite['invite_id']}", status_code=303)


@router.get("/join")
def join_form(request: Request):
    return templates.TemplateResponse(
        request,
        "join_org.html",
        {"token": "", "error": None},
        headers={"Referrer-Policy": "no-referrer"},
    )


@router.post("/join")
def join_submit(
    request: Request,
    token: str = Form(...),
    password: str = Form(...),
    confirm_password: str = Form(...),
    conn=Depends(get_db),
):
    if len(password) < 12:
        return templates.TemplateResponse(
            request,
            "join_org.html",
            {"token": token, "error": "Password must be at least 12 characters."},
            status_code=400,
            headers={"Referrer-Policy": "no-referrer"},
        )
    if password != confirm_password:
        return templates.TemplateResponse(
            request,
            "join_org.html",
            {"token": token, "error": "Password and confirmation do not match."},
            status_code=400,
            headers={"Referrer-Policy": "no-referrer"},
        )
    try:
        result = queries.accept_org_member_invite(conn, token, hash_password(password))
    except ValueError as exc:
        return templates.TemplateResponse(
            request,
            "join_org.html",
            {"token": "", "error": str(exc)},
            status_code=400,
            headers={"Referrer-Policy": "no-referrer"},
        )
    queries.record_org_membership_event(
        conn,
        result["org_id"],
        subject_user_id=result["user_id"],
        actor_user_id=result["invited_by"],
        event_type="member_added",
    )
    # The invitation link proved who they are and they just chose a password: sign them straight in.
    from webapp.routes.auth import _signed_in
    return _signed_in(conn, result["user_id"], None)


@router.post("/orgs/{org_id}/members/add")
def add_member_view(
    org_id: str, email: str = Form(...), user=Depends(require_org_admin), conn=Depends(get_db),
):
    email = email.strip()
    if not email:
        return RedirectResponse(_members_url(org_id, "Enter an email address."), status_code=303)
    try:
        result = queries.add_existing_user_to_org(conn, org_id, email)
    except ValueError as exc:
        return RedirectResponse(_members_url(org_id, str(exc)), status_code=303)
    if result.get("added"):
        queries.record_org_membership_event(
            conn, org_id, subject_user_id=result["user_id"], actor_user_id=str(user["id"]),
            event_type="member_added",
        )
    return RedirectResponse(_members_url(org_id), status_code=303)


@router.post("/orgs/{org_id}/members/{user_id}/remove")
def remove_member_view(
    org_id: str, user_id: str, request: Request,
    user=Depends(require_org_admin), conn=Depends(get_db),
):
    viewer_is_owner = bool(user.get("is_operator") or request.state.org_membership["is_owner"])
    target = queries.get_org_membership(conn, org_id, user_id)
    if not viewer_is_owner and target and (target["is_owner"] or target["is_admin"]):
        return RedirectResponse(
            _members_url(org_id, "Admins can only remove ordinary Members."), status_code=303,
        )
    result = queries.remove_org_member(conn, org_id, user_id)
    if not result["removed"]:
        return RedirectResponse(_members_url(org_id, result["error"]), status_code=303)
    queries.record_org_membership_event(
        conn, org_id, subject_user_id=user_id, actor_user_id=str(user["id"]),
        event_type="member_removed",
    )
    return RedirectResponse(_members_url(org_id), status_code=303)


@router.post("/orgs/{org_id}/members/{user_id}/promote")
def promote_member_view(
    org_id: str, user_id: str, user=Depends(require_org_owner), conn=Depends(get_db),
):
    result = queries.set_org_member_owner_flag(conn, org_id, user_id, True)
    if not result["updated"]:
        return RedirectResponse(_members_url(org_id, result["error"]), status_code=303)
    queries.record_org_membership_event(
        conn, org_id, subject_user_id=user_id, actor_user_id=str(user["id"]),
        event_type="owner_granted",
    )
    return RedirectResponse(_members_url(org_id), status_code=303)


@router.post("/orgs/{org_id}/members/{user_id}/work-role")
def set_member_work_role_view(
    org_id: str, user_id: str, work_role: str = Form(...), user=Depends(require_org_owner), conn=Depends(get_db),
):
    """Only the Owner designates leaders: they receive takeaways from project managers' own email
    and meetings (docs/pilot-spec.md). Confirms or declines a request, or changes the role."""
    membership = queries.get_org_membership(conn, org_id, user_id)
    if membership is None:
        return RedirectResponse(_members_url(org_id, "That person isn't a member here."), status_code=303)
    if work_role not in pilot_setup.role_options(membership):
        return RedirectResponse(_members_url(org_id, pilot_setup.refusal(work_role)), status_code=303)
    was_leader = pilot_setup.work_role(conn, org_id, user_id) == "leader"
    if work_role == pilot_setup.ADMIN_ROLE:
        pilot_setup.set_work_role(conn, org_id, user_id, work_role)
    else:
        pilot_setup.set_leader(conn, org_id, user_id, work_role == "leader")
    if was_leader != (work_role == "leader"):
        queries.record_org_membership_event(
            conn, org_id, subject_user_id=user_id, actor_user_id=str(user["id"]),
            event_type="leader_granted" if work_role == "leader" else "leader_revoked",
        )
    return RedirectResponse(_members_url(org_id), status_code=303)


@router.post("/orgs/{org_id}/members/{user_id}/demote")
def demote_member_view(
    org_id: str, user_id: str, user=Depends(require_org_owner), conn=Depends(get_db),
):
    result = queries.set_org_member_owner_flag(conn, org_id, user_id, False)
    if not result["updated"]:
        return RedirectResponse(_members_url(org_id, result["error"]), status_code=303)
    queries.record_org_membership_event(
        conn, org_id, subject_user_id=user_id, actor_user_id=str(user["id"]),
        event_type="owner_revoked",
    )
    return RedirectResponse(_members_url(org_id), status_code=303)


@router.post("/orgs/{org_id}/members/{user_id}/promote-admin")
def promote_admin_view(
    org_id: str, user_id: str, user=Depends(require_org_owner), conn=Depends(get_db),
):
    result = queries.set_org_member_admin_flag(conn, org_id, user_id, True)
    if not result["updated"]:
        return RedirectResponse(_members_url(org_id, result["error"]), status_code=303)
    queries.record_org_membership_event(
        conn, org_id, subject_user_id=user_id, actor_user_id=str(user["id"]),
        event_type="admin_granted",
    )
    return RedirectResponse(_members_url(org_id), status_code=303)


@router.post("/orgs/{org_id}/members/{user_id}/demote-admin")
def demote_admin_view(
    org_id: str, user_id: str, user=Depends(require_org_owner), conn=Depends(get_db),
):
    result = queries.set_org_member_admin_flag(conn, org_id, user_id, False)
    if not result["updated"]:
        return RedirectResponse(_members_url(org_id, result["error"]), status_code=303)
    queries.record_org_membership_event(
        conn, org_id, subject_user_id=user_id, actor_user_id=str(user["id"]),
        event_type="admin_revoked",
    )
    return RedirectResponse(_members_url(org_id), status_code=303)


@router.post("/orgs/{org_id}/members/{user_id}/access")
def update_member_access_view(
    org_id: str, user_id: str, request: Request,
    can_access_portfolio: str = Form(None), can_access_projects: str = Form(None),
    user=Depends(require_org_admin), conn=Depends(get_db),
):
    """Checkbox fields: an unchecked HTML checkbox simply isn't included in the form submission at
    all, so its Form(...) parameter arrives as None -- checked means present (any value)."""
    viewer_is_owner = bool(user.get("is_operator") or request.state.org_membership["is_owner"])
    target = queries.get_org_membership(conn, org_id, user_id)
    if not viewer_is_owner and target and (target["is_owner"] or target["is_admin"]):
        return RedirectResponse(
            _members_url(org_id, "Admins can only change access for ordinary Members."), status_code=303,
        )
    portfolio = can_access_portfolio is not None
    projects = can_access_projects is not None
    result = queries.set_org_member_area_access(conn, org_id, user_id, portfolio, projects)
    if not result["updated"]:
        return RedirectResponse(_members_url(org_id, result["error"]), status_code=303)
    queries.record_org_membership_event(
        conn, org_id, subject_user_id=user_id, actor_user_id=str(user["id"]),
        event_type="area_access_changed",
        can_access_portfolio=portfolio, can_access_projects=projects,
    )
    return RedirectResponse(_members_url(org_id), status_code=303)
