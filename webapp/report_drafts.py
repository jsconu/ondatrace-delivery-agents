"""Reviewable pilot status reports from shared project records, without a model call."""

from datetime import datetime, timezone

from pmo_agents import weekly_status
from webapp.work_overview import project_snapshots


def build_report(conn, org_id: str, project_ids: list[str], *, title: str, now=None) -> dict:
    now = now or datetime.now(timezone.utc)
    start, end = weekly_status.window(now)
    snapshots = project_snapshots(conn, org_id, project_ids, now)
    ids = list(snapshots)
    changes = weekly_status._confirmed(conn, org_id, ids, start, end, shareable=True)
    decisions = weekly_status._decisions(conn, org_id, ids, start, end, shareable=True)
    risks = weekly_status._open_risks(conn, ids, shareable_org_id=org_id)
    lines = [title, f"As of {now:%b %d, %Y %H:%M UTC}",
             f"Confirmed changes: {start:%b %d} to {end:%b %d, %Y}", ""]
    if len(ids) > 1:
        lines += [f"{len(ids)} projects | "
                  f"{sum(s['bucket'] == 'on_track' for s in snapshots.values())} on track | "
                  f"{sum(s['needs_update'] for s in snapshots.values())} need a health review", ""]
    gaps = []
    for snapshot in sorted(snapshots.values(), key=lambda p: p["project_name"].casefold()):
        pid = snapshot["id"]
        lines += [snapshot["project_name"].upper(), f"Health: {snapshot['health_label']}"]
        if snapshot["analyzed_at"]:
            lines.append(f"Last analyzed: {snapshot['analyzed_at']:%b %d, %Y}"
                         + (f" | Confidence: {snapshot['confidence']}" if snapshot["confidence"] else ""))
        else:
            lines.append("Last analyzed: not analyzed")
        lines += ["Project lead: " + (", ".join(snapshot["leads"]) or "Not assigned"),
                  "Target date: " + str(snapshot["target_completion_date"] or "Not set")]
        if snapshot["total_tasks"]:
            lines.append(f"Tracked work: {snapshot['done_tasks']} of {snapshot['total_tasks']} tasks complete "
                         f"({snapshot['percent_complete']}%). This covers work tracked in Ondatrace.")
        else:
            lines.append("Tracked work: no tasks available; progress is not yet known.")
        milestone = snapshot["next_milestone"]
        lines.append("Next milestone: " + (f"{weekly_status._say(milestone['name'], [], 'Delivery milestone')} — {milestone['target_date']}"
                                          if milestone else "No dated milestone set"))
        lines += ["", "Confirmed changes and decisions"]
        confirmed = sorted(changes.get(pid, []) + decisions.get(pid, []), key=lambda c: c["when"])
        lines += [f"- {c['text']}" for c in confirmed] or ["- No confirmed changes available for this report."]
        lines += ["", "Open high-priority risks and issues"]
        lines += [f"- {r['severity'].capitalize()} {r['kind']}: {r['text']}" for r in risks.get(pid, [])] or [
            "- No shared high-priority risks or issues recorded. This does not establish that the project has no risks."]
        lines += ["", "Next milestones (including overdue)"]
        for m in snapshot["milestones"][:5]:
            overdue = " — overdue" if m["target_date"] < now.date() else ""
            lines.append(f"- {m['target_date']}: {weekly_status._say(m['name'], [], 'Delivery milestone')}{overdue}"
                         + (f" | Owner: {weekly_status._say(m['owner'], [], 'Confirm owner')}" if m.get("owner") else ""))
        if not snapshot["milestones"]:
            lines.append("- Confirm the next delivery milestone.")
        missing = []
        if snapshot["needs_update"]:
            missing.append("refresh or review project health")
        if not snapshot["leads"]:
            missing.append("assign a project lead")
        if not snapshot["target_completion_date"]:
            missing.append("confirm the target date")
        if missing:
            gaps.append(f"{snapshot['project_name']}: " + "; ".join(missing) + ".")
        lines += ["", "Next steps / help needed", "- [Add your next step, owner, and date.]", ""]
    if not snapshots:
        lines += ["No projects available for this report.", ""]
    if gaps:
        lines += ["CHECK BEFORE SHARING"] + [f"- {gap}" for gap in gaps] + [""]
    lines += ["Prepared from shared project records and confirmed updates. Private source text and unconfirmed suggestions are excluded."]
    return {"title": title, "text": "\n".join(lines) + "\n", "snapshots": list(snapshots.values()),
            "gaps": gaps, "generated_at": now}
