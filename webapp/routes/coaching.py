"""Coaching pages: private, grounded coaching on a meeting, email or chat message the person pastes.

Everything here is scoped to the signed-in member (coaching/tools.py reads by user and org), so
one member's coaching is never visible to another -- owners included.
"""

from __future__ import annotations

import uuid
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse

from pmo_agents.coaching import rubric, settings as coaching_settings, tools
from pmo_agents.coaching.agent import CoachingInputError, coach
from pmo_agents.llm_client import LLMClient
from pmo_agents.llm_usage import AIUsageLimitError
from webapp.auth import require_org_access
from webapp.deps import get_db, get_llm_client
from webapp.templating import templates

router = APIRouter()


def _coaching_url(org_id: str, error: str | None = None, notice: str | None = None) -> str:
    if error:
        return f"/orgs/{org_id}/coaching?error={quote(error)}"
    return f"/orgs/{org_id}/coaching" + (f"?notice={quote(notice)}#make-it-yours" if notice else "")


def _settings(conn, org_id: str, user: dict) -> dict:
    return coaching_settings.fetch_settings(conn, org_id, str(user["id"]), user.get("role_category"))


def _render_home(request: Request, conn, org_id: str, user: dict, error: str | None = None,
                 notice: str | None = None, form: dict | None = None, status_code: int = 200):
    user_id = str(user["id"])
    prefs = _settings(conn, org_id, user)
    overview = tools.rating_overview(conn, org_id, user_id)
    overview.sort(key=lambda c: c["category"] not in prefs["focus"])
    return templates.TemplateResponse(request, "coaching.html", {
        "org_id": org_id, "active_nav": "coaching", "error": error, "notice": notice,
        "form": form or {"source_type": "meeting"},
        "settings": prefs, "levels": coaching_settings.LEVELS, "categories": rubric.CATEGORIES,
        "overview": overview,
        "reviews": tools.list_reviews(conn, org_id, user_id),
        "category_name": rubric.category_name,
    }, status_code=status_code)


@router.get("/orgs/{org_id}/coaching")
def coaching_home(
    request: Request, org_id: str, error: str | None = None, notice: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    return _render_home(request, conn, org_id, user, error=error, notice=notice)


@router.post("/orgs/{org_id}/coaching")
def create_coaching_review(
    request: Request,
    org_id: str,
    source_type: str = Form(...),
    title: str = Form(""),
    text: str = Form(""),
    speaker_name: str = Form(""),
    recorded_with_consent: str = Form(""),
    user=Depends(require_org_access),
    conn=Depends(get_db),
    llm_client: LLMClient = Depends(get_llm_client),
):
    user_id = str(user["id"])
    form = {"source_type": source_type, "title": title, "text": text, "speaker_name": speaker_name,
            "recorded_with_consent": bool(recorded_with_consent)}

    def keep_what_was_pasted(error: str):
        # Show the problem with the form still filled in: a long transcript shouldn't have to be pasted twice.
        return _render_home(request, conn, org_id, user, error=error, form=form, status_code=422)

    if source_type == "meeting" and not recorded_with_consent:
        return keep_what_was_pasted("Confirm that everyone in the meeting knew it was being recorded or transcribed.")
    if tools.reviews_today(conn, org_id, user_id) >= tools.DAILY_LIMIT:
        return keep_what_was_pasted(f"You've reached today's limit of {tools.DAILY_LIMIT} reviews. Try again tomorrow.")
    try:
        result = coach(source_type, title, text, llm_client, speaker_name=speaker_name,
                       settings=_settings(conn, org_id, user))
    except (CoachingInputError, AIUsageLimitError) as exc:
        return keep_what_was_pasted(str(exc))
    if not result.moments:
        return keep_what_was_pasted("There wasn't enough of your own words to coach on. Try a longer meeting or message.")
    review_id = tools.save_review(conn, org_id, user_id, result)
    return RedirectResponse(f"/orgs/{org_id}/coaching/{review_id}", status_code=303)


@router.post("/orgs/{org_id}/coaching/settings")
async def save_coaching_settings(
    request: Request, org_id: str, user=Depends(require_org_access), conn=Depends(get_db),
):
    form = await request.form()
    focus = [str(f) for f in form.getlist("focus")]
    if len(focus) > coaching_settings.MAX_FOCUS:
        return RedirectResponse(_coaching_url(org_id, "Pick up to two focus areas."), status_code=303)
    coaching_settings.save_preferences(conn, org_id, str(user["id"]), str(form.get("role_level") or ""), focus)
    return RedirectResponse(_coaching_url(org_id, notice="Saved. Your next reviews use these settings."), status_code=303)


@router.post("/orgs/{org_id}/coaching/guidelines")
async def save_coaching_guidelines(
    org_id: str, file: UploadFile | None = File(None), pasted: str = Form(""),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    try:
        if file is not None and file.filename:
            text = coaching_settings.extract_text(file.filename, await file.read(coaching_settings.UPLOAD_MAX_BYTES + 1))
            name = file.filename
        else:
            text, name = pasted, "Pasted guidelines"
        coaching_settings.save_guidelines(conn, org_id, str(user["id"]), name, text)
    except coaching_settings.GuidelinesError as exc:
        return RedirectResponse(_coaching_url(org_id, str(exc)), status_code=303)
    return RedirectResponse(_coaching_url(org_id, notice="Your company's expectations will shape your next reviews."), status_code=303)


@router.post("/orgs/{org_id}/coaching/guidelines/delete")
def delete_coaching_guidelines(org_id: str, user=Depends(require_org_access), conn=Depends(get_db)):
    coaching_settings.clear_guidelines(conn, org_id, str(user["id"]))
    return RedirectResponse(_coaching_url(org_id, notice="Removed. Back to Ondatrace's standard expectations."), status_code=303)


def _own_review(conn, org_id: str, user: dict, review_id: str) -> dict:
    try:
        uuid.UUID(review_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="not found") from None
    review = tools.fetch_review(conn, org_id, str(user["id"]), review_id)
    if review is None:
        raise HTTPException(status_code=404, detail="not found")
    return review


@router.get("/orgs/{org_id}/coaching/{review_id}")
def coaching_review_view(
    request: Request, org_id: str, review_id: str,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    review = _own_review(conn, org_id, user, review_id)
    return templates.TemplateResponse(request, "coaching_review.html", {
        "org_id": org_id, "active_nav": "coaching", "review": review,
        "categories": rubric.CATEGORIES, "labels": rubric.SCORE_LABELS,
    })


@router.post("/orgs/{org_id}/coaching/{review_id}/delete")
def delete_coaching_review(
    org_id: str, review_id: str, user=Depends(require_org_access), conn=Depends(get_db),
):
    _own_review(conn, org_id, user, review_id)
    tools.delete_review(conn, org_id, str(user["id"]), review_id)
    return RedirectResponse(_coaching_url(org_id), status_code=303)
