"""Private support intake, customer timelines and operator response records."""

from datetime import datetime
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents import support_cases
from pmo_agents.config import settings
from webapp.auth import require_operator, require_terms_accepted
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


@router.get("/support/cases")
def my_cases(request: Request, user=Depends(require_terms_accepted), conn=Depends(get_db)):
    orgs = conn.execute(
        """SELECT o.id,o.name FROM orgs o JOIN user_orgs m ON m.org_id=o.id
                          WHERE m.user_id=%s ORDER BY o.name""",
        (user["id"],),
    ).fetchall()
    return templates.TemplateResponse(
        request,
        "support_cases.html",
        {
            "cases": support_cases.list_mine(conn, user["id"]),
            "orgs": orgs,
            "request_id": str(uuid4()),
        },
    )


@router.post("/support/cases")
def create_case(
    request: Request,
    org_id: UUID = Form(...),
    request_id: UUID = Form(...),
    summary: str = Form(...),
    description: str = Form(...),
    priority: str = Form("normal"),
    user=Depends(require_terms_accepted),
    conn=Depends(get_db),
):
    try:
        case = support_cases.create_case(
            conn, str(org_id), user["id"], summary, description, str(request_id), priority
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return RedirectResponse(f"/support/cases/{case['org_id']}/{case['id']}", 303)


@router.get("/support/cases/{org_id}/{case_id}")
def case_view(
    org_id: UUID,
    case_id: UUID,
    request: Request,
    user=Depends(require_terms_accepted),
    conn=Depends(get_db),
):
    case = support_cases.get_mine(conn, str(org_id), user["id"], str(case_id))
    if case is None:
        raise HTTPException(404, "Case not found.")
    return templates.TemplateResponse(
        request,
        "support_case.html",
        {
            "case": case,
            "events": support_cases.events(conn, str(case_id)),
            "operator": False,
            "request_id": str(uuid4()),
        },
    )


@router.post("/support/cases/{org_id}/{case_id}/reply")
def reply(
    org_id: UUID,
    case_id: UUID,
    request_id: UUID = Form(...),
    body: str = Form(...),
    user=Depends(require_terms_accepted),
    conn=Depends(get_db),
):
    try:
        support_cases.customer_reply(
            conn, str(org_id), user["id"], str(case_id), body, str(request_id)
        )
    except PermissionError as exc:
        raise HTTPException(404, "Case not found.") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return RedirectResponse(f"/support/cases/{org_id}/{case_id}", 303)


@router.get("/admin/support")
def operator_queue(request: Request, user=Depends(require_operator), conn=Depends(get_db)):
    cases = conn.execute(
        """SELECT c.*,u.email AS reporter_email FROM support_cases c LEFT JOIN users u ON u.id=c.reporter_id ORDER BY (c.needs_reply_since IS NULL),
        response_due_at,created_at DESC LIMIT 200"""
    ).fetchall()
    pending = conn.execute("""SELECT count(*) AS total FROM support_case_alerts
        WHERE sent_at IS NULL AND cancelled_at IS NULL""").fetchone()["total"]
    return templates.TemplateResponse(
        request,
        "support_queue.html",
        {
            "cases": cases,
            "pending": pending,
            "contacts_configured": bool(
                settings.support_primary_email and settings.support_backup_email
            ),
        },
    )


@router.get("/admin/support/{case_id}")
def operator_case(
    case_id: UUID, request: Request, user=Depends(require_operator), conn=Depends(get_db)
):
    case = conn.execute(
        "SELECT c.*,u.email AS reporter_email FROM support_cases c LEFT JOIN users u ON u.id=c.reporter_id WHERE c.id=%s",
        (case_id,),
    ).fetchone()
    if case is None:
        raise HTTPException(404, "Case not found.")
    return templates.TemplateResponse(
        request,
        "support_case.html",
        {
            "case": case,
            "events": support_cases.events(conn, str(case_id), include_delivery=True),
            "operator": True,
            "request_id": str(uuid4()),
        },
    )


@router.post("/admin/support/{case_id}/record-response")
def record_response(
    case_id: UUID,
    request_id: UUID = Form(...),
    body: str = Form(...),
    delivery_reference: str = Form(...),
    sent_at: str = Form(...),
    next_update_at: str = Form(...),
    allow_resolution: bool = Form(False),
    user=Depends(require_operator),
    conn=Depends(get_db),
):
    try:
        support_cases.record_human_response(
            conn,
            str(case_id),
            user["id"],
            body,
            delivery_reference,
            datetime.fromisoformat(sent_at),
            datetime.fromisoformat(next_update_at),
            str(request_id),
            allow_resolution=allow_resolution,
        )
    except (ValueError, PermissionError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return RedirectResponse(f"/admin/support/{case_id}", 303)


@router.post("/support/cases/{org_id}/{case_id}/resolve")
def resolve(
    org_id: UUID,
    case_id: UUID,
    request_id: UUID = Form(...),
    user=Depends(require_terms_accepted),
    conn=Depends(get_db),
):
    try:
        support_cases.resolve_case(conn, str(org_id), user["id"], str(case_id), str(request_id))
    except PermissionError as exc:
        raise HTTPException(404, "Case not found.") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return RedirectResponse(f"/support/cases/{org_id}/{case_id}", 303)
