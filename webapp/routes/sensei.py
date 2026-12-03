"""Scoring endpoint for the Sensei mentor widget's "Learn more" scenario quiz (see
webapp/templating.py::_inject_sensei for how the widget's content itself is computed, and
webapp/templates/base.html for the widget markup). This is the only Sensei route -- the tip and
scenario shown on every page are computed by the shared context processor, not fetched here.

A correct answer awards a small number of points through the existing gamification ledger,
de-duplicated per (user, page_key, scenario_index) so repeatedly re-answering the same scenario
correctly doesn't farm points. An incorrect answer is never penalized -- Sensei is meant to
encourage engagement, not punish a wrong guess.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form
from fastapi.responses import RedirectResponse

from pmo_agents.gamification.points import record_activity
from pmo_agents.sensei.content import content_for
from webapp.auth import require_org_access
from webapp.deps import get_db

router = APIRouter()


@router.post("/orgs/{org_id}/sensei/answer")
def sensei_answer_view(
    org_id: str, page_key: str = Form(...), scenario_index: int = Form(...),
    answer_index: int = Form(...), next: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    scenarios = content_for(page_key)["extended"]["scenarios"]
    if 0 <= scenario_index < len(scenarios):
        scenario = scenarios[scenario_index]
        is_correct = answer_index == scenario["correct_index"]
        if is_correct:
            detail = f"{page_key}:{scenario_index}"
            already_awarded = conn.execute(
                "SELECT 1 FROM point_events WHERE user_id = %s AND event_type = 'sensei_scenario_correct' "
                "AND detail = %s",
                (user["id"], detail),
            ).fetchone()
            if already_awarded is None:
                record_activity(conn, user["id"], org_id, "sensei_scenario_correct", detail=detail)
    else:
        is_correct = False

    feedback = "correct" if is_correct else "incorrect"
    separator = "&" if "?" in next else "?"
    return RedirectResponse(
        url=f"{next}{separator}sensei_feedback={feedback}&sensei_scenario_index={scenario_index}",
        status_code=303,
    )
