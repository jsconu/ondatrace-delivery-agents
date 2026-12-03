"""Light/dark theme toggle. A plain form POST + cookie, no JS -- consistent with this app's
zero-JS, page-navigation convention (the same shape as the schedule waterfall/agile tab-nav).
No auth required -- a display preference, not project data.
"""

from __future__ import annotations

from fastapi import APIRouter, Form
from fastapi.responses import RedirectResponse

router = APIRouter()


@router.post("/theme")
def set_theme(theme: str = Form(...), next: str = Form("/orgs")):
    response = RedirectResponse(url=next, status_code=303)
    if theme == "dark":
        response.set_cookie("theme", "dark", max_age=60 * 60 * 24 * 365, httponly=True, samesite="lax")
    else:
        response.delete_cookie("theme")
    return response
