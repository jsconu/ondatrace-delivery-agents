"""Prepare, inspect and explicitly publish frozen portfolio review revisions."""
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from fastapi.responses import RedirectResponse

from pmo_agents import portfolio_reviews
from pmo_agents.resource_audit import record_export
from webapp.auth import require_org_access
from webapp.deps import get_db, get_pdf_renderer
from webapp.templating import templates

router = APIRouter()


def _read(conn,org,user,review):
    try:
        return portfolio_reviews.get(conn,org,str(user["id"]),str(review))
    except PermissionError as exc:
        raise HTTPException(403,str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(404,"Review is unavailable.") from exc


@router.get("/orgs/{org_id}/portfolio/reviews")
def index(org_id: str, request: Request, before_id: str = "",
          user=Depends(require_org_access), conn=Depends(get_db)):
    try:
        reviews = portfolio_reviews.list_reviews(conn,org_id,str(user["id"]),before_id)
    except PermissionError as exc:
        raise HTTPException(403,str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(404,"Review page is unavailable.") from exc
    today = datetime.now(timezone.utc).date()
    return templates.TemplateResponse(request,"portfolio_review_list.html",{
        "org_id":org_id,"active_nav":"portfolio",**reviews,"request_id":str(uuid4()),
        "period_start":today-timedelta(days=today.weekday()),"period_end":today})


@router.post("/orgs/{org_id}/portfolio/reviews/prepare")
def prepare(org_id: str, request_id: UUID = Form(...), period_start: str = Form(...),
            period_end: str = Form(...), title: str = Form("Portfolio review"),
            user=Depends(require_org_access), conn=Depends(get_db)):
    try:
        review = portfolio_reviews.prepare(conn,org_id,str(user["id"]),str(request_id),period_start,period_end,title)
    except PermissionError as exc:
        raise HTTPException(403,str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400,str(exc)) from exc
    return RedirectResponse(review["web_path"],303)


@router.get("/orgs/{org_id}/portfolio/reviews/series/{series_id}")
def latest(org_id: str, series_id: UUID, user=Depends(require_org_access), conn=Depends(get_db)):
    try:
        review = portfolio_reviews.latest(conn,org_id,str(user["id"]),str(series_id))
    except PermissionError as exc:
        raise HTTPException(403,str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(404,"Published review is unavailable.") from exc
    return RedirectResponse(review["web_path"],303)


@router.get("/orgs/{org_id}/portfolio/reviews/{review_id}")
def detail(org_id: str, review_id: UUID, request: Request,
           user=Depends(require_org_access), conn=Depends(get_db)):
    review = _read(conn,org_id,user,review_id)
    return templates.TemplateResponse(request,"portfolio_review.html",{
        "org_id":org_id,"active_nav":"portfolio","review":review,"request_id":str(uuid4())})


@router.post("/orgs/{org_id}/portfolio/reviews/{review_id}/publish")
def publish(org_id: str, review_id: UUID, request_id: UUID = Form(...), snapshot_hash: str = Form(...),
            confirm: bool = Form(False), user=Depends(require_org_access), conn=Depends(get_db)):
    try:
        review = portfolio_reviews.publish(conn,org_id,str(user["id"]),str(review_id),snapshot_hash,
                                            str(request_id),confirmed=confirm)
    except PermissionError as exc:
        raise HTTPException(403,str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from exc
    return RedirectResponse(review["web_path"],303)


@router.get("/orgs/{org_id}/portfolio/reviews/{review_id}/export.txt")
def export_text(org_id: str, review_id: UUID, user=Depends(require_org_access), conn=Depends(get_db)):
    review = _read(conn,org_id,user,review_id)
    text = portfolio_reviews.as_text(review)
    record_export(conn,org_id=org_id,actor_user_id=str(user["id"]),object_type="portfolio_review",
                  object_id=str(review_id),action="export_document",destination="browser")
    return Response(text,media_type="text/plain",headers={
        "Content-Disposition":f'attachment; filename="portfolio-review-{review_id}-r{review["revision"]}.txt"',
        "Cache-Control":"private, no-store"})


@router.get("/orgs/{org_id}/portfolio/reviews/{review_id}/export.pdf")
def export_pdf(org_id: str, review_id: UUID, user=Depends(require_org_access), conn=Depends(get_db),
               pdf_renderer=Depends(get_pdf_renderer)):
    review = _read(conn,org_id,user,review_id)
    html = templates.get_template("portfolio_review_pdf.html").render({"review":review,"org_id":org_id})
    pdf = pdf_renderer.render(html)
    record_export(conn,org_id=org_id,actor_user_id=str(user["id"]),object_type="portfolio_review",
                  object_id=str(review_id),action="export_pdf",destination="browser")
    return Response(pdf,media_type="application/pdf",headers={
        "Content-Disposition":f'attachment; filename="portfolio-review-{review_id}-r{review["revision"]}.pdf"',
        "Cache-Control":"private, no-store"})
