"""Coaching in the workflow: a one or two sentence tip on each Today item, linking to the full tip.

Each kind of attention item maps to the coaching category it most depends on. When the person has
their own coaching in that category, the tip is their most recent "try next time" advice and links
to that moment; otherwise it's a general tip that links to the Coaching page. Tips are built for the
signed-in person only, from their own reviews, so coaching stays private.
"""

from __future__ import annotations

from pmo_agents.coaching import rubric

KIND_CATEGORY = {
    "contradiction": "decisions",
    "cross_project_impact": "alignment",
    "decision_needed": "decisions",
    "decision_outcome": "decisions",
    "proposed_change": "risk",
}

GENERAL_TIPS = {
    "decisions": "Close this with an owner, a date, and who else needs to know. Say all three out loud before moving on.",
    "alignment": "Ask who else is building on this. The teams downstream usually hear last.",
    "risk": "If someone calls this \"a bit tight\", ask what that means in days and what would have to slip.",
    "clarity": "Lead with the decision you need, then the reason. Details go last.",
    "listening": "Ask an open question and let the silence sit before you fill it.",
    "presence": "Acknowledge the bad news first, then move to what happens next.",
}

TIP_MAX = 200
LOOKBACK_DAYS = 60


def _clip(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= TIP_MAX else text[: TIP_MAX - 1].rstrip() + "…"


def _latest_personal_tips(conn, org_id: str, user_id: str) -> dict[str, dict]:
    rows = conn.execute(
        "SELECT id, moments FROM coaching_reviews WHERE org_id = %s AND user_id = %s "
        "AND created_at > now() - make_interval(days => %s) ORDER BY created_at DESC",
        (org_id, user_id, LOOKBACK_DAYS),
    ).fetchall()
    tips: dict[str, dict] = {}
    for row in rows:
        for index, moment in enumerate(row["moments"] or []):
            category = moment.get("category")
            if moment.get("kind") == "try" and category not in tips and moment.get("try_instead"):
                tips[category] = {"review_id": str(row["id"]), "index": index, "text": moment["try_instead"]}
    return tips


def tips_for_items(conn, org_id: str, user_id: str, items: list[dict]) -> None:
    """Set item["coaching_tip"] = {"text", "href", "personal", "category_name"} on each item whose
    kind maps to a coaching category."""
    personal = _latest_personal_tips(conn, org_id, user_id)
    for item in items:
        category = KIND_CATEGORY.get(item.get("kind"))
        if not category:
            continue
        mine = personal.get(category)
        if mine:
            item["coaching_tip"] = {
                "text": _clip(mine["text"]), "personal": True, "category_name": rubric.category_name(category),
                "href": f"/orgs/{org_id}/coaching/{mine['review_id']}#moment-{mine['index']}",
            }
        else:
            item["coaching_tip"] = {
                "text": GENERAL_TIPS[category], "personal": False, "category_name": rubric.category_name(category),
                "href": f"/orgs/{org_id}/coaching",
            }
