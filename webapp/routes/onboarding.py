"""First-login role questionnaire (Phase 52) -- a soft, skippable nudge, not a hard gate like the
Terms of Use flow. resolve_post_login_destination (webapp/auth.py) redirects here exactly once,
right after a fresh login/signup, when the user's role_category is still unanswered; this page
records an answer (or a deliberate skip) and sends the user on to their original destination.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from webapp import queries
from webapp.auth import get_current_user, shortcut_single_org_destination
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()

ROLE_OPTIONS = [
    ("ceo_founder", "CEO / Founder"),
    ("svp_vp", "SVP / VP"),
    ("portfolio_manager", "Portfolio Manager"),
    ("project_manager", "Project Manager"),
    ("team_member", "Team Member"),
    ("other", "Other"),
]
_VALID_ROLE_CATEGORIES = {value for value, _ in ROLE_OPTIONS} | {"skipped"}


@router.get("/onboarding/role")
def role_questionnaire_form(
    request: Request, next: str | None = None, error: str | None = None, user=Depends(get_current_user),
):
    """Deliberately depends on get_current_user only, not require_terms_accepted -- this page IS
    the resolution path for a first-login nudge, so it can't itself require completing something
    else first."""
    return templates.TemplateResponse(
        request, "onboarding_role.html", {"next": next, "role_options": ROLE_OPTIONS, "error": error},
    )


@router.post("/onboarding/role")
def role_questionnaire_submit(
    request: Request, role_category: str = Form(...), next: str | None = Form(None),
    user=Depends(get_current_user), conn=Depends(get_db),
):
    if role_category not in _VALID_ROLE_CATEGORIES:
        err = quote("Please choose one of the listed options.")
        nxt = f"&next={quote(next)}" if next else ""
        return RedirectResponse(url=f"/onboarding/role?error={err}{nxt}", status_code=303)
    queries.set_user_role(conn, user["id"], role_category)
    destination = shortcut_single_org_destination(conn, user["id"], next or "/orgs")
    return RedirectResponse(url=destination, status_code=303)
