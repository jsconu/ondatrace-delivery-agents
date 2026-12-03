"""The pages a person sees when connecting an AI assistant to Ondatrace (pmo_agents/mcp_auth.py):
approving or declining a sign-in, and the list of connected assistants they can disconnect."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from pmo_agents import mcp_auth, mcp_rollout
from pmo_agents.config import settings
from webapp.auth import require_terms_accepted
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


def _page(request: Request, name: str, context: dict, status_code: int = 200):
    return templates.TemplateResponse(request, name, context, status_code=status_code)


def _expired(request: Request):
    return _page(request, "mcp_approve.html", {"expired": True}, status_code=410)


@router.get("/mcp/approve/{request_id}")
def approve_view(request_id: str, request: Request, user=Depends(require_terms_accepted), conn=Depends(get_db)):
    pending = mcp_auth.pending_request(conn, request_id)
    if pending is None:
        return _expired(request)
    orgs = mcp_rollout.allowed_orgs_for_user(conn, str(user["id"]))
    return _page(request, "mcp_approve.html", {
        "expired": False, "request_id": request_id, "pending": pending,
        "orgs": orgs, "not_enabled": not orgs, "scope_labels": mcp_auth.SCOPE_LABELS,
        "decide_offered": settings.mcp_decide_enabled,
    }, status_code=200 if orgs else 403)


@router.post("/mcp/approve/{request_id}")
def approve_submit(
    request_id: str, request: Request, decision: str = Form(...), org_id: str = Form(""),
    suggest: str = Form(""), decide: str = Form(""), user=Depends(require_terms_accepted), conn=Depends(get_db),
):
    if decision != "approve":
        destination = mcp_auth.deny(conn, request_id)
    else:
        try:
            uuid.UUID(org_id)
        except ValueError:
            return _expired(request)
        scopes = ["read"] + (["suggest"] if suggest == "yes" else []) + (["decide"] if decide == "yes" else [])
        try:
            destination = mcp_auth.approve(conn, request_id, str(user["id"]), org_id, scopes)
        except ValueError:
            if not mcp_rollout.org_allowed(conn, org_id, str(user["id"])):
                return _page(request, "mcp_approve.html", {"expired": False, "not_enabled": True, "orgs": [],
                                                           "pending": None}, status_code=403)
            return _expired(request)
    if destination is None:
        return _expired(request)
    # Back to the assistant, at the address it registered and the sign-in endpoint already checked.
    return RedirectResponse(url=destination, status_code=303)


@router.get("/account/assistants")
def assistants_view(request: Request, message: str | None = None,
                    user=Depends(require_terms_accepted), conn=Depends(get_db)):
    return _page(request, "account_assistants.html", {
        "grants": mcp_auth.list_grants(conn, str(user["id"])), "message": message,
        "active_nav": "claude-access",
        "scope_labels": mcp_auth.SCOPE_LABELS,
    })


@router.post("/account/assistants/{grant_id}/disconnect")
def disconnect_assistant(grant_id: str, user=Depends(require_terms_accepted), conn=Depends(get_db)):
    try:
        uuid.UUID(grant_id)
    except ValueError:
        return RedirectResponse(url="/account/assistants", status_code=303)
    mcp_auth.revoke_grant(conn, grant_id, str(user["id"]))
    return RedirectResponse(url="/account/assistants?message=Disconnected.", status_code=303)
