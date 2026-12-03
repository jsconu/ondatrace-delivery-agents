"""The project manager's weekly status draft and the leader's portfolio summary (docs/pilot-spec.md,
"Reports"), built without AI from what people confirmed.

- A project manager's draft covers the projects they run, using confirmed items only: changes they or
  a colleague accepted, decisions recorded, risks and issues still open, and what's coming up. A
  disputed item isn't confirmed until the dispute is resolved, so it's left out.
- The leader's summary covers every project they can see: the same confirmed items per project, the
  cross-project consequences and escalations, then a separate "not yet confirmed" section with the
  suggestions still waiting for their project manager (takeaways only, as on Today).

Wording that repeats a source's quote is replaced (leader_sharing.repeats_source): a draft goes out to
other people and must never carry what was said in someone's meeting or email. AI wording on top of
this structure comes later, in the real-AI trial; this is the structure and the fallback.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from pmo_agents.leader_sharing import repeats_source, sensitive

WEEK = timedelta(days=7)
_FIELD_WORDS = {"due_date": "due date", "planned_start_date": "start date", "status": "status", "owner": "owner",
                "title": "name", "target_completion_date": "target completion date"}


def window(now: datetime | None = None) -> tuple[datetime, datetime]:
    end = now or datetime.now(timezone.utc)
    return end - WEEK, end


def _excerpts(refs) -> list[str]:
    return [str(r["excerpt"]) for r in (refs or []) if isinstance(r, dict) and r.get("excerpt")]


def _say(text: str | None, refs, fallback: str) -> str:
    """The item's own words, unless they repeat a source's quote."""
    text = (text or "").strip()
    excerpts = _excerpts(refs)
    # Copyable reports may be forwarded. Reject sensitive source excerpts and paraphrases,
    # and use a stricter three-word quote match here than the six-word Today threshold.
    return fallback if (not text or sensitive(text) or any(sensitive(e) for e in excerpts)
                        or repeats_source(text, excerpts, run=3)) else text


def _when(value) -> str:
    """A proposed date for people ("Nov 4, 2026"), or the value as given if it isn't one."""
    try:
        day = value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
    except ValueError:
        return str(value)
    return f"{day:%b} {day.day}, {day.year}"


def _change(row: dict) -> dict:
    """One confirmed change in plain words, with its kind for grouping."""
    value = row["proposed_value"]
    target, field = row["target_type"], row["field_name"]
    if target in ("risk", "issue") and field == "create":
        value = value or {}
        severity = value.get("severity") or "medium"
        return {"kind": "risk" if target == "risk" else "issue", "severity": severity,
                "text": _say(value.get("description"), row["evidence_refs"], f"A new {severity} {target}")}
    if target == "task" and field == "create":
        title = (value or {}).get("title") or "a task"
        return {"kind": "task", "text": f"New task: {_say(title, row['evidence_refs'], 'a new task')}"}
    words = _FIELD_WORDS.get(field, (field or "detail").replace("_", " "))
    subject = row["task_title"] or row["project_name"]
    if field in ("due_date", "planned_start_date", "target_completion_date"):
        text = f"{subject}: {words} moved to {_when(value)}"
        return {"kind": "date", "text": _say(text, row["evidence_refs"], "A project date changed")}
    text = f"{subject}: {words} set to {value}"
    return {"kind": "change", "text": _say(text, row["evidence_refs"], "A confirmed project change")}


def _projects(conn, org_id: str, project_ids: list[str] | None) -> list[dict]:
    if project_ids is not None and not project_ids:
        return []
    sql = "SELECT id, project_name FROM projects WHERE org_id = %s AND status <> 'closed'"
    params: list = [org_id]
    if project_ids is not None:
        sql += " AND id = ANY(%s::uuid[])"
        params.append([str(p) for p in project_ids])
    return [dict(r, id=str(r["id"])) for r in conn.execute(sql + " ORDER BY lower(project_name)", params).fetchall()]


def _confirmed(conn, org_id: str, project_ids: list[str], start: datetime, end: datetime, *, shareable=False) -> dict[str, list[dict]]:
    from pmo_agents.portfolio_intelligence import item_actions
    rows = conn.execute(
        "SELECT p.id, p.project_id, p.target_type, p.field_name, p.proposed_value, p.evidence_refs, p.reviewed_at, "
        "pr.project_name, t.title AS task_title FROM state_change_proposals p JOIN projects pr ON pr.id = p.project_id "
        "LEFT JOIN tasks t ON p.target_type = 'task' AND t.id::text = p.target_id::text "
        "WHERE p.org_id = %s AND p.status = 'accepted' AND p.reviewed_at >= %s AND p.reviewed_at < %s "
        "AND p.project_id = ANY(%s::uuid[]) ORDER BY p.reviewed_at", (org_id, start, end, project_ids)).fetchall()
    disputed = item_actions.disputed(conn, org_id, "proposal", [str(r["id"]) for r in rows])
    out: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        if shareable and not _shareable(conn, org_id, r["evidence_refs"]):
            continue
        if str(r["id"]) not in disputed:
            out[str(r["project_id"])].append({**_change(dict(r)), "when": r["reviewed_at"]})
    return out


def _decisions(conn, org_id: str, project_ids: list[str], start: datetime, end: datetime, *, shareable=False) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = defaultdict(list)
    for r in conn.execute(
            "SELECT project_id, decision_text, evidence_refs, COALESCE(decided_at, created_at) AS at FROM decision_records "
            "WHERE org_id = %s AND status = 'active' AND COALESCE(decided_at, created_at) >= %s "
            "AND COALESCE(decided_at, created_at) < %s AND project_id = ANY(%s::uuid[]) ORDER BY 4",
            (org_id, start, end, project_ids)).fetchall():
        if shareable and not _shareable(conn, org_id, r["evidence_refs"]):
            continue
        out[str(r["project_id"])].append({"kind": "decision", "when": r["at"],
                                          "text": _say(r["decision_text"], r["evidence_refs"], "A decision was recorded")})
    return out


def _shareable(conn, org_id, refs):
    from pmo_agents.source_access import evidence_is_org_readable
    return evidence_is_org_readable(conn, org_id, refs)


def _open_risks(conn, project_ids: list[str], *, shareable_org_id=None) -> dict[str, list[dict]]:
    """High and critical risks and issues still open: what a reader needs to keep in mind."""
    out: dict[str, list[dict]] = defaultdict(list)
    for kind, sql in (
            ("risk", "SELECT project_id, risk_description AS text, severity, evidence FROM risk_register "
                     "WHERE still_open AND project_id = ANY(%s::uuid[]) AND severity IN ('high', 'critical')"),
            ("issue", "SELECT project_id, issue_description AS text, severity, evidence FROM issue_log "
                      "WHERE status = 'open' AND project_id = ANY(%s::uuid[]) AND severity IN ('high', 'critical')")):
        for r in conn.execute(sql + " ORDER BY severity DESC", (project_ids,)).fetchall():
            if shareable_org_id and not _shareable(conn, shareable_org_id, r["evidence"]):
                continue
            out[str(r["project_id"])].append({"kind": kind, "severity": r["severity"],
                                              "text": _say(r["text"], r["evidence"], f"An open {r['severity']} {kind}")})
    return out


def _cross_project(conn, org_id: str, project_ids: list[str]) -> list[dict]:
    rows = conn.execute(
        "SELECT f.id, f.headline, f.severity, f.affected_project_ids, f.evidence_refs FROM portfolio_findings f "
        "WHERE f.org_id = %s AND f.status = 'open' AND f.finding_type = 'cross_project_impact' "
        "AND f.affected_project_ids ?| %s::text[] ORDER BY f.first_observed_at DESC LIMIT 20",
        (org_id, [str(p) for p in project_ids])).fetchall()
    names = {p["id"]: p["project_name"] for p in _projects(conn, org_id, None)}
    return [{"id": str(r["id"]), "title": _say(r["headline"], r["evidence_refs"], "A cross-project consequence needs attention"), "severity": r["severity"],
             "projects": [names.get(str(p), "a project") for p in r["affected_project_ids"] or []]} for r in rows]


def _upcoming(conn, project_ids: list[str], today: date) -> list[dict]:
    rows = conn.execute(
        "SELECT t.title, t.due_date, p.project_name FROM tasks t JOIN projects p ON p.id = t.project_id "
        "WHERE t.project_id = ANY(%s::uuid[]) AND t.status NOT IN ('done', 'cancelled') AND t.due_date IS NOT NULL "
        "AND t.due_date BETWEEN %s AND %s ORDER BY t.due_date LIMIT 12", (project_ids, today, today + timedelta(days=14))).fetchall()
    return [{**dict(r), "title": _say(r["title"], [], "An upcoming task")} for r in rows]


def _build(conn, org_id: str, projects: list[dict], start: datetime, end: datetime) -> dict:
    ids = [p["id"] for p in projects]
    confirmed, decisions, risks = _confirmed(conn, org_id, ids, start, end), _decisions(conn, org_id, ids, start, end), _open_risks(conn, ids)
    cards = []
    for p in projects:
        changes = sorted(confirmed.get(p["id"], []) + decisions.get(p["id"], []), key=lambda c: c["when"])
        cards.append({**p, "changes": changes, "open": risks.get(p["id"], [])})
    every = [c for card in cards for c in card["changes"]]
    return {
        "start": start, "end": end, "projects": cards,
        "counts": {"confirmed": len(every), "decisions": sum(c["kind"] == "decision" for c in every),
                   "dates": sum(c["kind"] == "date" for c in every),
                   "risks": sum(c["kind"] in ("risk", "issue") for c in every),
                   "open_high": sum(len(card["open"]) for card in cards)},
        "cross_project": _cross_project(conn, org_id, ids) if ids else [],
        "upcoming": _upcoming(conn, ids, end.date()) if ids else [],
    }


def pm_draft(conn, org_id: str, user_id: str, now: datetime | None = None) -> dict:
    """The weekly draft for the projects this person runs."""
    from pmo_agents.project_members import user_project_ids
    start, end = window(now)
    return _build(conn, org_id, _projects(conn, org_id, list(user_project_ids(conn, org_id, user_id))), start, end)


def leader_summary(conn, org_id: str, view, project_ids: list[str] | None, now: datetime | None = None) -> dict:
    """The portfolio summary for a leader: everything they can see, then what's not yet confirmed.
    `view` is the leader's AttentionView, so "not yet confirmed" follows Today's visibility rule."""
    start, end = window(now)
    summary = _build(conn, org_id, _projects(conn, org_id, project_ids), start, end)
    waiting = [i for i in view.queue(limit=50, project_ids=project_ids, per_source=True)
               if i.get("kind") == "proposed_change"]
    summary["unconfirmed"] = [{**i, "headline": _say(i.get("headline"), [], "A suggestion needs confirmation")}
                              for i in waiting[:20]]
    summary["counts"]["unconfirmed"] = len(waiting)
    from pmo_agents.portfolio_intelligence import item_actions
    summary["escalations"] = [a for a in item_actions.from_others(conn, org_id, view.viewer_id, view.can_see, days=7)
                              if a["action"] == "escalate"]
    return summary


def as_text(summary: dict, *, title: str) -> str:
    """The plain-text version to copy into an email or chat."""
    lines = [title, f"Week of {summary['start']:%b %d} to {summary['end']:%b %d}", ""]
    for card in summary["projects"]:
        if not card["changes"] and not card["open"]:
            continue
        lines.append(card["project_name"].upper())
        lines += [f"- {c['text']}" for c in card["changes"]]
        lines += [f"- Still open ({c['severity']} {c['kind']}): {c['text']}" for c in card["open"]]
        lines.append("")
    if summary.get("cross_project"):
        lines.append("ACROSS PROJECTS")
        lines += [f"- {c['title']} ({' -> '.join(c['projects'])})" for c in summary["cross_project"]]
        lines.append("")
    if summary.get("upcoming"):
        lines.append("COMING UP")
        lines += [f"- {u['due_date']:%b %d}: {u['title']} ({u['project_name']})" for u in summary["upcoming"]]
        lines.append("")
    if summary.get("unconfirmed"):
        lines.append("NOT YET CONFIRMED BY THE PROJECT MANAGER")
        lines += [f"- {i['headline']}" for i in summary["unconfirmed"]]
    return "\n".join(lines).strip() + "\n"

