from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from webapp import queries
from webapp.auth import require_terms_accepted
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


@router.get("/orgs")
def list_orgs_view(request: Request, user=Depends(require_terms_accepted), conn=Depends(get_db)):
    """A normal account (self-service signup always creates exactly one org; the Members page can
    no longer add an existing account to a second one) has exactly one org, so this becomes
    Today's real home page for everyone in practice -- every path that used to land here (the
    header logo, the bare "/" redirect, a post-login destination that fell through without the
    single-org login shortcut already catching it) transparently ends up on Today with zero
    picker in between. The list view itself is NOT deleted -- it's the correct fallback for the
    genuinely rare 0-org (a freshly CLI-created account with no org yet) or 2+-org (the operator
    CLI's own still-intact multi-org support, e.g. a pilot account spun up across a few demo
    orgs) case, where there's no single unambiguous "home" to jump to."""
    orgs = queries.list_orgs_for_user(conn, user["id"])
    if len(orgs) == 1:
        return RedirectResponse(url=f"/orgs/{orgs[0]['id']}/today", status_code=303)
    return templates.TemplateResponse(request, "orgs_list.html", {"orgs": orgs})
