"""What would a pending date change squeeze downstream? A deterministic check, made before anyone decides.

When a meeting says vendor validation now finishes May 15 instead of May 1, the change lands as a proposal. A person
about to decide needs to know which other projects wait on it. This follows the recorded links between projects
(dependency and sequence only) from the project the change is for, and compares the proposed date with each downstream
project's own dates:

- the project's target completion date, and
- its open milestones.

A date is "newly squeezed" when it sits between the current date and the proposed one: it was fine before and is not
now. A date that was already earlier than the current upstream date is reported as "already behind", slipping further.
Dates after the proposed one are not mentioned.

No model is involved, so previewing costs nothing and returns the same answer for the same data. It is a prompt to look,
not a forecast: a link between projects does not say which of their dates actually depend on each other, and nothing
here changes any date.

What the viewer may see is respected. A downstream project (or an intermediate one on the path) the viewer cannot see is
left out entirely, with no count, and so is any path whose supporting evidence they may not read.
"""
from __future__ import annotations

from datetime import date, datetime

from pmo_agents.portfolio_intelligence.attention_view import _member_scope
from pmo_agents.portfolio_intelligence.cross_project import fetch_active_relationships
from pmo_agents.portfolio_intelligence.decision_diffusion import _relationship_places
from pmo_agents.source_access import can_see, evidence_readers

# Only these say one project's dates follow another's.
TIMING_LINKS = frozenset({"dependency", "sequence"})
DATE_FIELDS = {("project", "target_completion_date"), ("task", "due_date")}
DONE_MILESTONES = ("done", "complete", "completed", "closed", "cancelled", "canceled")
MAX_MILESTONES = 5

NOTE = ("This follows recorded links between projects and compares dates only. A link doesn't say which dates truly "
        "depend on each other, so treat it as a prompt to check. Nothing has been changed.")


def _as_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def preview(conn, org_id: str, viewer_user_id: str, proposal_id: str) -> dict | None:
    """The downstream effect of an open proposal that moves a project or task date, or None when it isn't one."""
    proposal = conn.execute(
        "SELECT id, project_id, target_type, field_name, proposed_value, current_value, status "
        "FROM state_change_proposals WHERE id = %s AND org_id = %s", (proposal_id, org_id)).fetchone()
    if (proposal is None or proposal["status"] != "open" or proposal["project_id"] is None
            or (proposal["target_type"], proposal["field_name"]) not in DATE_FIELDS):
        return None
    return preview_dates(conn, org_id, viewer_user_id, str(proposal["project_id"]),
                         proposal["current_value"], proposal["proposed_value"])


def preview_dates(conn, org_id, viewer_user_id, origin, current_value, proposed_value):
    new, current = _as_date(proposed_value), _as_date(current_value)
    if new is None:
        return None

    scope = _member_scope(conn, org_id, viewer_user_id)
    visible = lambda project_ids: scope is None or all(str(p) in scope for p in project_ids)  # noqa: E731
    relationships = fetch_active_relationships(conn, org_id)
    by_id = {str(r["id"]): r for r in relationships}

    downstream, checked = [], 0
    for place in _relationship_places(relationships, origin):
        if not all(step["relationship_type"] in TIMING_LINKS for step in place["path"]):
            continue
        if not visible(place["project_ids"]) or not can_see(evidence_readers(conn, org_id, place["evidence_refs"]), viewer_user_id):
            continue
        checked += 1
        project = conn.execute(
            "SELECT id, project_name, target_completion_date FROM projects WHERE id = %s AND org_id = %s",
            (place["target_project_id"], org_id)).fetchone()
        if project is None:
            continue
        squeezed = _squeeze(project["target_completion_date"], current, new)
        milestones = []
        for m in conn.execute(
            "SELECT name, target_date, status FROM project_milestones WHERE project_id = %s AND target_date IS NOT NULL "
            "AND lower(coalesce(status, '')) <> ALL(%s) ORDER BY target_date, name", (project["id"], list(DONE_MILESTONES))
        ).fetchall():
            effect = _squeeze(m["target_date"], current, new)
            if effect:
                milestones.append({"milestone": m["name"], "date": _as_date(m["target_date"]).isoformat(),
                                   "effect": effect["effect"], "days_after": effect["days_after"]})
        if not squeezed and not milestones:
            continue
        link_ids = [step["relationship_id"] for step in place["path"]]
        inferred = any(by_id.get(i, {}).get("execution_graph_id") for i in link_ids)
        downstream.append({
            "project": project["project_name"], "project_id": str(project["id"]), "connections": place["depth"],
            "path": [step["source_project_name"] for step in place["path"]] + [place["path"][-1]["target_project_name"]],
            "link_type": place["path"][0]["relationship_type"],
            "link_basis": "inferred from sources and verified" if inferred else "recorded by a person",
            **({"target_completion_date": _as_date(project["target_completion_date"]).isoformat(), **squeezed} if squeezed else {}),
            "milestones": milestones[:MAX_MILESTONES],
        })
    downstream.sort(key=lambda d: (d["connections"], d["project"]))
    return {
        "proposed_date": new.isoformat(), "current_date": current.isoformat() if current else None,
        "downstream_projects_checked": checked, "possible_conflicts": downstream, "note": NOTE,
    }


def _squeeze(downstream_date, current: date | None, new: date) -> dict | None:
    """How the proposed upstream date relates to one downstream date, or None when it doesn't matter."""
    target = _as_date(downstream_date)
    if target is None or target >= new:
        return None
    if current is None or target >= current:
        return {"effect": "newly_squeezed", "days_after": (new - target).days}
    if new > current:
        return {"effect": "already_behind_and_slipping", "days_after": (new - target).days}
    return None
