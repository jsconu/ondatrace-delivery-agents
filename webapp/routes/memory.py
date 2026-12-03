"""Owner-facing review page for agent memory (pmo_agents/memory.py, migration 073): approve or
dismiss lessons the Retrospective Agent proposed, forget active memories, and add one by hand.
Owner-only, like automation -- an active memory is fed into every future agent run for the whole
org, which makes approving one an org-level decision, not ordinary project work.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from pmo_agents import memory
from webapp.auth import require_org_owner
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


def _memory_url(org_id: str, error: str | None = None) -> str:
    url = f"/orgs/{org_id}/memory"
    if error:
        url += f"?error={quote(error)}"
    return url


@router.get("/orgs/{org_id}/memory")
def memory_view(
    org_id: str, request: Request, error: str | None = None,
    user=Depends(require_org_owner), conn=Depends(get_db),
):
    grouped = memory.fetch_memories_for_review(conn, org_id)
    return templates.TemplateResponse(
        request, "org_memory.html",
        {
            "org_id": org_id, "active_nav": "memory", "proposed": grouped["proposed"], "active": grouped["active"],
            "kinds": memory.KINDS, "max_length": memory.MAX_CONTENT_LENGTH, "error": error,
        },
    )


@router.post("/orgs/{org_id}/memory")
def add_memory_view(
    org_id: str, kind: str = Form(...), content: str = Form(...), tags: str = Form(""),
    user=Depends(require_org_owner), conn=Depends(get_db),
):
    try:
        memory.remember(
            conn, org_id, kind=kind, content=content, source="manual",
            tags=tags.split(","), created_by=user["id"],
        )
    except ValueError as exc:
        return RedirectResponse(url=_memory_url(org_id, str(exc)), status_code=303)
    return RedirectResponse(url=_memory_url(org_id), status_code=303)


@router.post("/orgs/{org_id}/memory/{memory_id}/approve")
def approve_memory_view(
    org_id: str, memory_id: str, user=Depends(require_org_owner), conn=Depends(get_db),
):
    if not memory.approve(conn, org_id, memory_id, user["id"]):
        return RedirectResponse(
            url=_memory_url(org_id, "That memory could not be approved (not found or already reviewed)."),
            status_code=303,
        )
    return RedirectResponse(url=_memory_url(org_id), status_code=303)


@router.post("/orgs/{org_id}/memory/{memory_id}/archive")
def archive_memory_view(
    org_id: str, memory_id: str, user=Depends(require_org_owner), conn=Depends(get_db),
):
    if not memory.archive(conn, org_id, memory_id, user["id"]):
        return RedirectResponse(
            url=_memory_url(org_id, "That memory could not be removed (not found or already removed)."),
            status_code=303,
        )
    return RedirectResponse(url=_memory_url(org_id), status_code=303)
