"""Review/approve/reject/send routes for comms_drafts. No route here calls run_comms_draft --
draft generation stays agent/CLI-driven; this UI only reviews what already exists (explicit
non-goal, see Phase 9's plan Context).
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents.comms_agent.tools import fetch_source_records, update_draft_text
from pmo_agents.connectors.delivery import send_comms_draft
from pmo_agents.connectors.errors import ConnectorError, DraftNotApprovedError
from pmo_agents.connectors.tools import (
    fetch_draft_for_send,
    list_deliveries_for_draft,
    list_org_connectors,
    mark_draft_approved,
    reject_draft,
)
from pmo_agents.email_sync.base import EmailClient
from pmo_agents.email_sync.tools import fetch_connections_for_user as fetch_email_connections_for_user
from pmo_agents.email_sync.tools import send_draft_via_email
from webapp import queries
from webapp.auth import require_org_access
from webapp.deps import get_db, get_gmail_client, get_outlook_client
from webapp.templating import templates

router = APIRouter()


def _detail_url(org_id: str, draft_id: str, error: str | None = None) -> str:
    url = f"/orgs/{org_id}/drafts/{draft_id}"
    if error:
        url += f"?error={quote(error)}"
    return url


@router.get("/orgs/{org_id}/drafts/{draft_id}")
def draft_detail_view(
    org_id: str, draft_id: str, request: Request, error: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    draft = fetch_draft_for_send(conn, draft_id)
    if draft is None:
        raise HTTPException(status_code=404, detail="draft not found")

    source_records = fetch_source_records(conn, draft.get("source_refs") or [])
    connectors = list_org_connectors(conn, org_id, category="comms")
    deliveries = list_deliveries_for_draft(conn, draft_id)
    email_connections = fetch_email_connections_for_user(conn, user["id"])
    project = (
        queries.fetch_project(conn, org_id, str(draft["project_id"])) if draft.get("project_id") else None
    )
    draft.update(queries.classify_comms_type_and_urgency(conn, draft.get("source_refs") or []))

    return templates.TemplateResponse(
        request, "draft_detail.html",
        {
            "org_id": org_id, "draft": draft, "source_records": source_records,
            "connectors": connectors, "deliveries": deliveries, "error": error,
            "email_connections": email_connections, "project": project,
        },
    )


@router.post("/orgs/{org_id}/drafts/{draft_id}/edit")
def edit_draft(
    org_id: str, draft_id: str, draft_text: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    result = update_draft_text(conn, draft_id, draft_text)
    if not result["updated"]:
        return RedirectResponse(
            _detail_url(org_id, draft_id, "This draft is no longer editable (already approved/rejected)."),
            status_code=303,
        )
    return RedirectResponse(_detail_url(org_id, draft_id), status_code=303)


@router.post("/orgs/{org_id}/drafts/{draft_id}/approve")
def approve_draft(org_id: str, draft_id: str, user=Depends(require_org_access), conn=Depends(get_db)):
    try:
        mark_draft_approved(conn, org_id, draft_id, approved_by=user["email"])
    except ValueError as exc:
        return RedirectResponse(_detail_url(org_id, draft_id, str(exc)), status_code=303)
    return RedirectResponse(_detail_url(org_id, draft_id), status_code=303)


@router.post("/orgs/{org_id}/drafts/{draft_id}/reject")
def reject_draft_view(
    org_id: str, draft_id: str, reason: str = Form(""),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    try:
        reject_draft(conn, org_id, draft_id, reason=reason or None)
    except ValueError as exc:
        return RedirectResponse(_detail_url(org_id, draft_id, str(exc)), status_code=303)
    return RedirectResponse(_detail_url(org_id, draft_id), status_code=303)


@router.post("/orgs/{org_id}/drafts/{draft_id}/send")
def send_draft_view(
    org_id: str, draft_id: str, org_connector_id: str = Form(...), channel: str = Form(""),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    try:
        result = send_comms_draft(conn, org_id, draft_id, org_connector_id, channel or None)
    except (DraftNotApprovedError, ConnectorError, ValueError) as exc:
        return RedirectResponse(_detail_url(org_id, draft_id, str(exc)), status_code=303)

    if not result["sent"]:
        return RedirectResponse(_detail_url(org_id, draft_id, result["error"]), status_code=303)
    return RedirectResponse(_detail_url(org_id, draft_id), status_code=303)


@router.post("/orgs/{org_id}/drafts/{draft_id}/send-email")
def send_draft_via_email_view(
    org_id: str, draft_id: str, connection_id: str = Form(...), to_address: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
    gmail_client: EmailClient = Depends(get_gmail_client),
    outlook_client: EmailClient = Depends(get_outlook_client),
):
    """A NEW, parallel send path alongside (never replacing) the existing connector-dropdown Slack
    send form above -- sends via the CURRENT USER's own connected personal email account, not an
    org-level connector."""
    connections = fetch_email_connections_for_user(conn, user["id"])
    connection = next((c for c in connections if str(c["id"]) == connection_id), None)
    if connection is None:
        return RedirectResponse(_detail_url(org_id, draft_id, "No such connected email account."), status_code=303)

    email_client = gmail_client if connection["provider"] == "google" else outlook_client
    try:
        result = send_draft_via_email(conn, org_id, draft_id, user["id"], connection_id, email_client, to_address)
    except (DraftNotApprovedError, ValueError) as exc:
        return RedirectResponse(_detail_url(org_id, draft_id, str(exc)), status_code=303)

    if not result["sent"]:
        return RedirectResponse(_detail_url(org_id, draft_id, result["error"]), status_code=303)
    return RedirectResponse(_detail_url(org_id, draft_id), status_code=303)
