"""Notifications now render on /orgs/{org_id}/today (webapp/routes/daily_focus.py), per the
user's own request to combine Today, Getting Started, and Notifications into one page. This route
stays only as a redirect, mirroring getting_started.py's own redirect for the same reason. The
mark-read/dismiss POST actions are unchanged, just redirecting to /today now instead of back here.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents.docs_export.base import DocsClient
from pmo_agents.docs_export.sections import build_digest_doc_sections
from pmo_agents.docs_export.tools import export_document, fetch_connections_for_user as fetch_docs_connections_for_user
from pmo_agents.notifications.tools import dismiss_notification, fetch_notification, mark_notification_read
from webapp.auth import require_org_access
from webapp.deps import get_db, get_google_docs_client, get_word_docs_client

router = APIRouter()


@router.get("/orgs/{org_id}/notifications")
def notifications_redirect(org_id: str):
    return RedirectResponse(url=f"/orgs/{org_id}/today", status_code=303)


@router.post("/orgs/{org_id}/notifications/{notification_id}/read")
def mark_read_view(
    org_id: str, notification_id: str, user=Depends(require_org_access), conn=Depends(get_db),
):
    result = mark_notification_read(conn, org_id, notification_id)
    if not result["updated"]:
        raise HTTPException(status_code=404, detail="notification not found")
    return RedirectResponse(url=f"/orgs/{org_id}/today", status_code=303)


@router.post("/orgs/{org_id}/notifications/{notification_id}/dismiss")
def dismiss_view(
    org_id: str, notification_id: str, user=Depends(require_org_access), conn=Depends(get_db),
):
    result = dismiss_notification(conn, org_id, notification_id)
    if not result["updated"]:
        raise HTTPException(status_code=404, detail="notification not found")
    return RedirectResponse(url=f"/orgs/{org_id}/today", status_code=303)


@router.post("/orgs/{org_id}/notifications/{notification_id}/export-doc/{connection_id}")
def export_notification_doc_view(
    org_id: str, notification_id: str, connection_id: str,
    user=Depends(require_org_access), conn=Depends(get_db),
    google_docs_client: DocsClient = Depends(get_google_docs_client),
    word_docs_client: DocsClient = Depends(get_word_docs_client),
):
    """Only a saved digest (kind='digest') has anything meaningful to export -- a milestone alert
    is a one-line fact, not a document worth publishing."""
    url = f"/orgs/{org_id}/today"
    notification = fetch_notification(conn, org_id, notification_id)
    if notification is None or notification["kind"] != "digest":
        raise HTTPException(status_code=404, detail="no exportable digest with that id")

    connection = next(
        (c for c in fetch_docs_connections_for_user(conn, user["id"]) if str(c["id"]) == connection_id), None,
    )
    if connection is None:
        return RedirectResponse(url=f"{url}?error={quote('No such connected docs account.')}", status_code=303)

    docs_client = google_docs_client if connection["provider"] == "google" else word_docs_client
    sections = build_digest_doc_sections(notification)
    try:
        result = export_document(
            conn, user["id"], connection_id, docs_client, "digest", notification_id, notification["title"], sections,
        )
    except Exception as exc:
        return RedirectResponse(url=f"{url}?error={quote(f'Could not export to a document ({exc}).')}", status_code=303)
    return RedirectResponse(url=f"{url}?doc_exported={quote(result['external_url'] or '')}", status_code=303)
