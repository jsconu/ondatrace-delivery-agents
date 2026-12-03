"""Comms-draft review-queue reads scoped to a project or an org, plus the live "Comms Type"/
"Urgency" classification they're annotated with -- distinct from everything comms_agent/connectors
otherwise do (single-draft/single-connector operations)."""

from __future__ import annotations

from pmo_agents.comms_agent.tools import fetch_source_records

_COMMS_TYPE_LABELS = {
    "status": "Status Update", "risk": "Risk Alert", "issue": "Issue Alert",
    "portfolio": "Portfolio Report", "digest": "Digest",
}


def classify_comms_type_and_urgency(conn, source_refs: list) -> dict:
    """Best-effort, auto-suggested "Comms Type"/"Urgency" labels for a draft's list-view row --
    derived live from its own source_refs, never stored/persisted, so they always reflect the
    CURRENT state of the underlying status/risk/issue rows (a since-resolved risk correctly stops
    reading as "high urgency" without needing any write-back to comms_drafts itself).

    comms_type: a human label per distinct source_type referenced, joined if the draft cites more
    than one kind of source. urgency: the worst-case reading across every record that actually
    resolves -- an off_track status (or, for a portfolio rollup, any off_track project in its own
    portfolio_health) or an open high/critical risk or issue is "High"; an at_risk status/project
    or an open medium-severity risk/issue is "Medium"; everything else (including a draft whose
    sources don't resolve to anything) is "Low"."""
    if not source_refs:
        return {"comms_type": "General Update", "urgency": "Low"}

    types_seen = []
    for ref in source_refs:
        label = _COMMS_TYPE_LABELS.get(ref.get("source_type"))
        if label and label not in types_seen:
            types_seen.append(label)
    comms_type = " + ".join(types_seen) if types_seen else "General Update"

    urgency = "Low"
    for record in fetch_source_records(conn, source_refs):
        source_type = record.get("source_type")
        if source_type == "status" and record.get("overall_status") == "off_track":
            return {"comms_type": comms_type, "urgency": "High"}
        if source_type == "status" and record.get("overall_status") == "at_risk":
            urgency = "Medium"
        elif source_type == "portfolio":
            health = record.get("portfolio_health") or {}
            if (health.get("off_track") or {}).get("count"):
                return {"comms_type": comms_type, "urgency": "High"}
            if (health.get("at_risk") or {}).get("count"):
                urgency = "Medium"
        elif source_type in ("risk", "issue"):
            is_open = record.get("still_open") if source_type == "risk" else record.get("status") == "open"
            if is_open and record.get("severity") in ("high", "critical"):
                return {"comms_type": comms_type, "urgency": "High"}
            if is_open and record.get("severity") == "medium":
                urgency = "Medium"
    return {"comms_type": comms_type, "urgency": urgency}


def _annotate_drafts_with_type_and_urgency(conn, drafts: list[dict]) -> list[dict]:
    for draft in drafts:
        draft.update(classify_comms_type_and_urgency(conn, draft.get("source_refs") or []))
    return drafts


def list_comms_drafts_for_project(conn, project_id: str, approval_status: str | None = None) -> list[dict]:
    """The project-scoped Reports & Comms page's own list -- already keyed on the project
    directly, unlike list_org_level_comms_drafts below (needs project_id IS NULL instead)."""
    if approval_status is None:
        rows = conn.execute(
            "SELECT * FROM comms_drafts WHERE project_id = %s ORDER BY created_at DESC", (project_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM comms_drafts WHERE project_id = %s AND approval_status = %s ORDER BY created_at DESC",
            (project_id, approval_status),
        ).fetchall()
    return _annotate_drafts_with_type_and_urgency(conn, [dict(r) for r in rows])


def list_org_level_comms_drafts(conn, org_id: str, approval_status: str | None = None) -> list[dict]:
    """The portfolio-level Reports & Comms page's own list -- org-level drafts only
    (project_id IS NULL), the mirror image of list_comms_drafts_for_project."""
    if approval_status is None:
        rows = conn.execute(
            "SELECT * FROM comms_drafts WHERE org_id = %s AND project_id IS NULL ORDER BY created_at DESC",
            (org_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM comms_drafts WHERE org_id = %s AND project_id IS NULL AND approval_status = %s "
            "ORDER BY created_at DESC",
            (org_id, approval_status),
        ).fetchall()
    return _annotate_drafts_with_type_and_urgency(conn, [dict(r) for r in rows])


def set_project_comms_settings(conn, project_id: str, comms_cadence_days: int | None, comms_default_audience: str | None) -> dict:
    """comms_default_audience is validated against the real enum BEFORE touching the DB (same
    fail-closed-with-a-returned-error style as schedule.tools.create_dependency), so a bad value
    never relies on the CHECK constraint raising a raw exception up through the route."""
    valid_audiences = {"internal_team", "client_stakeholder", "executive", "escalation"}
    if comms_default_audience is not None and comms_default_audience not in valid_audiences:
        return {"updated": False, "error": f"invalid audience: {comms_default_audience!r}"}
    conn.execute(
        "UPDATE projects SET comms_cadence_days = %s, comms_default_audience = %s WHERE id = %s",
        (comms_cadence_days, comms_default_audience, project_id),
    )
    return {"updated": True}
