"""Review the due date from one specific Jira ticket against the decision for that same task."""
from datetime import date
from uuid import UUID

from pmo_agents.provenance import source_url


def comparison(conn, org, detail):
    impact = detail.get("diffusion") or {}
    if (detail.get("takeaway_only") or detail.get("currently_supported") is False
            or not impact.get("currently_observed") or impact.get("observation") != "divergent"
            or not impact["artifact_key"].startswith("source:")):
        return None
    row = conn.execute("""
        SELECT s.external_id, s.external_source, s.observed_values, s.url, s.observed_at, d.applied_change
        FROM task_sources s JOIN tasks t ON t.id=s.task_id JOIN projects p ON p.id=t.project_id
        JOIN decision_records d ON d.project_id=p.id AND d.org_id=p.org_id
        WHERE p.org_id=%s AND d.id=%s AND d.status='active'
          AND d.applied_change->>'target_type'='task' AND d.applied_change->>'target_id'=t.id::text
          AND d.applied_change->>'field'='due_date' AND s.source IN ('jira','jira_cloud_ppm')
          AND s.id::text=%s AND s.external_id IS NOT NULL
    """, (org, impact["decision_id"], impact["artifact_key"][7:])).fetchone()
    if not row:
        return None
    from pmo_agents.portfolio_intelligence.decision_diffusion import _sources_behind
    source_fresh = not _sources_behind(conn, org, [row])
    actual = row["observed_values"].get("due_date")
    approved = row["applied_change"].get("value")
    try:
        dates = [date.fromisoformat(d) for d in (actual, approved)]
    except (ValueError, TypeError):
        return None
    if actual == approved or actual != impact["observed_value"] or approved != impact["expected_value"]:
        return None
    cycle = conn.execute("SELECT jira_date_cycle FROM portfolio_findings WHERE org_id=%s AND id=%s",
                         (org, detail["id"])).fetchone()["jira_date_cycle"]
    token = f"{impact['id']}:{actual}:{approved}:{cycle}"
    labels = [f"{d:%b} {d.day}, {d.year}" for d in dates]
    ticket = row["external_id"]
    url = source_url(row["url"])
    status = status_for(conn, detail["id"], token, labels)
    reply = conn.execute("SELECT reason FROM jira_date_replies WHERE finding_id=%s AND comparison=%s "
                         "ORDER BY recorded_at DESC LIMIT 1",(detail["id"],token)).fetchone()
    return dict(source_fresh=source_fresh, reply_note=reply["reason"] if reply else None, ticket=ticket, comparison=token, jira_date=labels[0], approved_date=labels[1],
                assignee=row["observed_values"].get("owner"), assignee_email=row["observed_values"].get("owner_email"), url=url, status=status,
                last_read=row["observed_at"].isoformat(), subject=f"Quick date check: {ticket}",
                body=f"Hi, could you help me confirm the right date for {ticket}?\n\n"
                     f"Jira currently shows {labels[0]}, while our approved plan has {labels[1]}.\n\n"
                     f"Which date should we work to? If {labels[1]} is right, could you update Jira? "
                     f"If {labels[0]} is right, please let me know so we can review the plan.\n\nThanks!"
                     + (f"\n\nJira ticket: {url}" if url else ""))


def status_for(conn, finding, comparison, labels):
    reply = conn.execute("SELECT outcome FROM jira_date_replies WHERE finding_id=%s AND comparison=%s "
                         "ORDER BY recorded_at DESC LIMIT 1", (finding, comparison)).fetchone()
    if reply:
        return {"jira": f"{labels[0]} confirmed · plan review pending",
                "approved": f"{labels[1]} confirmed · Jira update pending",
                "explained": "Difference explained"}[reply["outcome"]]
    sent = conn.execute("SELECT 1 FROM mcp_message_drafts WHERE finding_id=%s AND jira_comparison=%s "
                        "AND status='accepted' LIMIT 1", (finding, comparison)).fetchone()
    return "Waiting for a reply" if sent else "Awaiting confirmation"


def refresh_finding(conn, org, impact_id, impact):
    import json
    try:
        actual = date.fromisoformat(impact["observed_value"])
        approved = date.fromisoformat(impact["expected_value"])
    except (ValueError, TypeError):
        return
    finding = conn.execute("SELECT id,status,reviewed_by,jira_date_pair,jira_date_cycle,jira_last_difference_at FROM portfolio_findings "
                           "WHERE org_id=%s AND evidence_refs @> %s::jsonb FOR UPDATE",
                           (org, json.dumps([{"decision_impact_id":str(impact_id)}]))).fetchone()
    if not finding:
        return
    previous = finding["jira_date_pair"]
    if actual == approved:
        # A matching import from the connected Jira project closes only a previously tracked difference.
        if not previous or previous == "matched" or not impact["jira_fresh"]:
            return
        if not finding["jira_last_difference_at"] or impact["jira_observed_at"] <= finding["jira_last_difference_at"]:
            return
        connected = conn.execute("SELECT 1 FROM org_connectors WHERE org_id=%s AND id::text=%s "
                                 "AND enabled AND connector_type='jira_cloud_ppm'",
                                 (org, impact["jira_connector"])).fetchone()
        if connected and finding["status"] in ("open","acknowledged"):
            conn.execute("UPDATE portfolio_findings SET status='resolved',reviewed_at=now(),resolved_at=now(),"
                         "reviewed_by='Jira sync',jira_date_pair='matched' WHERE id=%s", (finding["id"],))
        return
    pair = f"{actual}:{approved}"
    cycle = finding["jira_date_cycle"] + int(bool(previous and previous != pair))
    token = f"{impact_id}:{pair}:{cycle}"
    labels = [f"{d:%b} {d.day}, {d.year}" for d in (actual, approved)]
    status = status_for(conn, finding["id"], token, labels)
    # Reply tracking must not replace the source-freshness warning on Today.
    headline = (f"{impact['jira_ticket']} · {labels[0]} in Jira · {status}" if impact["jira_fresh"]
                else f"Can't check {impact['jira_ticket']}: Jira is out of date")
    reopen = previous == "matched" or (previous and previous != pair and finding["status"] == "resolved")
    conn.execute("UPDATE portfolio_findings SET headline=%s, jira_date_pair=%s,jira_date_cycle=%s,jira_last_difference_at=%s,"
                 "status=CASE WHEN %s THEN 'open' ELSE status END, resolved_at=CASE WHEN %s THEN NULL ELSE resolved_at END "
                 "WHERE id=%s", (headline,pair,cycle,impact["jira_observed_at"],bool(reopen),bool(reopen),finding["id"]))


def publish_status(conn, finding, token, check, status):
    pair = ":".join(token.split(":")[1:3])
    cycle = int(token.rsplit(":",1)[1])
    headline = (f"{check['ticket']} · Jira last showed {check['jira_date']} · {status}" if check["source_fresh"]
                else f"Can't check {check['ticket']}: Jira is out of date")
    conn.execute("UPDATE portfolio_findings SET headline=%s,jira_date_pair=%s WHERE id=%s AND jira_date_cycle=%s "
                 "AND (jira_date_pair IS NULL OR jira_date_pair=%s) AND status IN ('open','acknowledged')",
                 (headline,pair,finding,cycle,pair))


def record_reply(conn, org, member, finding, token, outcome, reason, request_id):
    from pmo_agents.mcp_messages import item
    from pmo_agents.mcp_schedule import managed_project
    from pmo_agents.portfolio_intelligence.decision_diffusion import review_impact
    from pmo_agents.config import settings

    if not settings.mcp_decide_enabled or org not in settings.mcp_decide_org_ids.split(","):
        raise PermissionError("Date replies are unavailable for this organization.")
    UUID(request_id)
    reason = reason.strip()
    if outcome not in ("jira", "approved", "explained") or not 1 <= len(reason) <= 1000:
        raise ValueError("Choose an outcome and record who confirmed it or why the dates differ.")
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("portfolio-findings:" + org,))
        detail = item(conn, org, member, finding)
        impact = detail.get("diffusion") or {}
        manager = managed_project(conn, org, member, impact["target_project_id"], lock=True) if impact else None
        if not manager or detail.get("takeaway_only"):
            raise PermissionError("The assigned project manager can record the reply.")
        values = (finding, member, token, outcome, reason)
        prev = conn.execute("SELECT finding_id,user_id,comparison,outcome,reason FROM jira_date_replies WHERE request_id=%s",
                            (request_id,)).fetchone()
        if prev:
            if tuple(str(prev[k]) for k in ("finding_id","user_id","comparison","outcome","reason")) != values:
                raise ValueError("Reopen the finding before recording this reply.")
        else:
            current = comparison(conn, org, detail)
            if not current or current["comparison"] != token or detail["status"] not in ("open","acknowledged"):
                raise ValueError("The dates or finding changed. Reopen it before recording the reply.")
            conn.execute("INSERT INTO jira_date_replies(request_id,finding_id,user_id,comparison,outcome,reason) "
                         "VALUES(%s,%s,%s,%s,%s,%s)", (request_id,*values))
            status = status_for(conn, finding, token, [current["jira_date"], current["approved_date"]])
            publish_status(conn, finding, token, current, status)
            if outcome == "explained":
                review_impact(conn,org,str(impact["id"]),"resolved",manager["email"],reason)
                conn.execute("UPDATE portfolio_findings SET status='resolved',resolved_at=now(),reviewed_at=now(),reviewed_by=%s "
                             "WHERE org_id=%s AND id=%s", (manager["email"],org,finding))
    return dict(organization_id=org, viewer_user_id=member, finding_id=finding, request_id=request_id, outcome=outcome)
