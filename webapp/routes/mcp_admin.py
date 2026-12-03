"""Looking into, and controlling, assistant (MCP) access.

- /orgs/{org_id}/assistant-activity: an organization admin sees what assistants did in their own organization:
  who, which assistant, which tool, outcome, time. Never the arguments or any source text (pmo_agents/mcp_audit.py).
- /admin/mcp: an operator enables or disables named customers for assistants while the global `mcp` pilot switch
  stays paused, and can search events across organizations (pmo_agents/mcp_rollout.py).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from pmo_agents import mcp_audit, mcp_rollout
from pmo_agents.config import settings
from webapp.auth import require_operator, require_org_admin
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


def _uuid_or_none(value: str | None) -> str | None:
    try:
        return str(uuid.UUID(value)) if value else None
    except ValueError:
        return None


def _clean(value: str | None, allowed: tuple[str, ...] | None = None) -> str | None:
    value = (value or "").strip()
    if not value or (allowed is not None and value not in allowed):
        return None
    return value[:60]


@router.get("/orgs/{org_id}/assistant-activity")
def org_activity(org_id: str, request: Request, outcome: str = "", tool: str = "", before: int = 0,
                 user=Depends(require_org_admin), conn=Depends(get_db)):
    events = mcp_audit.list_events(
        conn, org_id=org_id, outcome=_clean(outcome, mcp_audit.OUTCOMES), tool=_clean(tool),
        before_id=before or None, limit=100)
    return templates.TemplateResponse(request, "mcp_activity.html", {
        "org_id": org_id, "events": events, "outcome": outcome, "tool": tool, "outcomes": mcp_audit.OUTCOMES,
        "scope": "org", "next_before": events[-1]["id"] if len(events) == 100 else None,
        "retention_days": max(30, settings.mcp_audit_retention_days),
    })


@router.get("/admin/mcp")
def admin_mcp(request: Request, org_id: str = "", outcome: str = "", tool: str = "", message: str = "",
              user=Depends(require_operator), conn=Depends(get_db)):
    events = mcp_audit.list_events(
        conn, org_id=_uuid_or_none(org_id), outcome=_clean(outcome, mcp_audit.OUTCOMES), tool=_clean(tool), limit=100)
    return templates.TemplateResponse(request, "mcp_activity.html", {
        "org_id": org_id, "events": events, "outcome": outcome, "tool": tool, "outcomes": mcp_audit.OUTCOMES,
        "scope": "operator", "rollout": mcp_rollout.list_rollout(conn), "message": message, "next_before": None,
        "orgs": [dict(r) for r in conn.execute("SELECT id, name FROM orgs ORDER BY name").fetchall()],
        "retention_days": 0,
    })


@router.post("/admin/mcp/enable")
def admin_mcp_enable(org_id: str = Form(...), allow_suggest: str = Form(""), note: str = Form(""),
                     days: int = Form(0), designated_emails: str = Form(""),
                     user=Depends(require_operator), conn=Depends(get_db)):
    org = _uuid_or_none(org_id)
    if org is None:
        return RedirectResponse("/admin/mcp?message=Choose an organization.", status_code=303)
    designated = None
    emails = [e.strip().lower() for e in designated_emails.replace(";", ",").replace("\n", ",").split(",") if e.strip()]
    if emails:
        rows = conn.execute(
            "SELECT u.id, lower(u.email) AS email FROM users u JOIN user_orgs uo ON uo.user_id = u.id "
            "WHERE uo.org_id = %s AND lower(u.email) = ANY(%s)", (org, emails)).fetchall()
        if len(rows) != len(set(emails)):
            return RedirectResponse("/admin/mcp?message=Every designated email must belong to a member of that organization.",
                                    status_code=303)
        designated = [str(r["id"]) for r in rows]
    expires = datetime.now(timezone.utc) + timedelta(days=days) if 0 < days <= 365 else None
    try:
        mcp_rollout.enable_org(conn, org, user["email"], allow_suggest=allow_suggest == "yes", note=note,
                               expires_at=expires, allowed_user_ids=designated)
    except ValueError as exc:
        return RedirectResponse(f"/admin/mcp?message={exc}", status_code=303)
    return RedirectResponse("/admin/mcp?message=Enabled.", status_code=303)


@router.post("/admin/mcp/disable")
def admin_mcp_disable(org_id: str = Form(...), reason: str = Form(""), revoke_grants: str = Form(""),
                      user=Depends(require_operator), conn=Depends(get_db)):
    org = _uuid_or_none(org_id)
    if org is not None:
        mcp_rollout.disable_org(conn, org, user["email"], reason=reason, revoke_grants=revoke_grants == "yes")
    return RedirectResponse("/admin/mcp?message=Disabled.", status_code=303)
