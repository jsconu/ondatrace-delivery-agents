"""Larger-text accessibility toggle (Phase 39). A plain form POST + cookie, no JS -- mirrors
webapp/routes/theme.py's exact shape. No auth required -- a display preference, not project data.
"""

from __future__ import annotations

from fastapi import APIRouter, Form
from fastapi.responses import RedirectResponse

router = APIRouter()


@router.post("/text-size")
def set_text_size(text_size: str = Form(...), next: str = Form("/orgs")):
    response = RedirectResponse(url=next, status_code=303)
    if text_size == "large":
        response.set_cookie("text_size", "large", max_age=60 * 60 * 24 * 365, httponly=True, samesite="lax")
    else:
        response.delete_cookie("text_size")
    return response
