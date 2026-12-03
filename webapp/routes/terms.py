from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from webapp.auth import NotAuthenticatedError, get_current_user, has_accepted_current_terms, record_terms_acceptance
from webapp.deps import get_db
from webapp.templating import templates
from webapp.terms import TERMS_TEXT, terms_sections

router = APIRouter()


@router.get("/terms")
def terms_page(request: Request, next: str | None = None, conn=Depends(get_db)):
    """Public, so anyone (and Google's and Zoom's app reviewers) can read the terms. Signed in, it is
    also where a user who hasn't accepted yet accepts, so it never requires acceptance itself."""
    try:
        user = get_current_user(request, conn)
    except NotAuthenticatedError:
        user = None
    needs_acceptance = user is not None and not has_accepted_current_terms(conn, str(user["id"]))
    return templates.TemplateResponse(request, "terms.html", {"terms_text": TERMS_TEXT, "terms": terms_sections(), "next": next,
                                                              "signed_in": user is not None,
                                                              "needs_acceptance": needs_acceptance,
                                                              "setup_mode": needs_acceptance})


@router.get("/privacy")
def privacy_page(request: Request):
    """Public: anyone can read it before signing up or signing in."""
    return templates.TemplateResponse(request, "privacy.html", {})


@router.post("/terms/accept")
def accept_terms(
    request: Request,
    next: str | None = Form(None),
    authorized_data: str | None = Form(None),
    ai_limitations: str | None = Form(None),
    user=Depends(get_current_user),
    conn=Depends(get_db),
):
    if authorized_data != "yes" or ai_limitations != "yes":
        raise HTTPException(status_code=400, detail="Both acknowledgments are required.")
    record_terms_acceptance(conn, user["id"])
    return RedirectResponse(url=next or "/orgs", status_code=303)
