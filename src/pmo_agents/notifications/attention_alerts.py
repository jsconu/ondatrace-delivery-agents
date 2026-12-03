"""Alerts when something important changes on Today (migration 065).

A high or critical attention finding produces one alert the first time it appears, and another only if
its severity rises. Everything else stays in Today and the periodic digests, so alerts stay rare
enough to be worth reading.

Findings are keyed by what they are about, not by id: cross_project.py resolves and re-inserts its
findings on every portfolio cycle, so the same problem gets a new id each time. alert_key() is built
from the finding type and its evidence refs, which stay the same across those re-inserts.

An alert never goes to someone who couldn't open the finding it links to. That is the same rule the
finding's own page applies (attention_view.members_who_can_see): the member can read every source
the finding rests on, and it is within their Today scope -- a project manager without Portfolio
access sees only their own projects. A finding every member can
open goes to the shared notifications inbox (kind='attention_alert'), which every member sees on
Today, and is emailed to everyone. Otherwise it is emailed only to the members who can open it and
kept out of the shared inbox. If nobody can, nothing is sent, but the alert is still recorded so it
isn't retried every cycle. Slack delivery is not wired: the org's Slack connector reads a
channel as a source, and posting alerts into that channel would feed them back in as new signals.
"""

from __future__ import annotations

import hashlib
import json

from pmo_agents.config import settings
from pmo_agents.notifications.email import default_email_sender
from pmo_agents.portfolio_intelligence.attention import contradiction_headline
from pmo_agents.portfolio_intelligence.attention_view import members_who_can_see

ALERT_SEVERITIES = ("high", "critical")
_RANK = {"high": 1, "critical": 2}


def alert_key(finding: dict) -> str:
    """A stable identity for a finding across cross-project re-inserts: its type plus its evidence
    refs in canonical order. Two findings about the same risk and relationship share a key."""
    refs = sorted(json.dumps(r, sort_keys=True) for r in (finding.get("evidence_refs") or []))
    raw = json.dumps({"type": finding.get("finding_type"), "refs": refs}, sort_keys=True)
    return f"{finding.get('finding_type')}:{hashlib.sha256(raw.encode()).hexdigest()[:32]}"


def _detail_url(org_id: str, finding_id: str) -> str | None:
    base = (settings.app_base_url or "").rstrip("/")
    return f"{base}/orgs/{org_id}/today/items/finding/{finding_id}" if base else None


def _message(org_id: str, finding: dict, headline: str, worse: bool) -> tuple[str, str]:
    prefix = "Now more serious" if worse else "Needs attention"
    title = f"{prefix}: {headline}"
    lines = [headline, ""]
    if finding.get("explanation"):
        lines.append(finding["explanation"])
    if finding.get("suggested_action"):
        lines += ["", f"Next step: {finding['suggested_action']}"]
    url = _detail_url(org_id, str(finding["id"]))
    lines += ["", f"See the evidence: {url}" if url else "Open Today in Ondatrace to see the evidence."]
    return title, "\n".join(lines)


def send_attention_alerts(conn, org_id: str, email_sender=None) -> dict:
    """Alert on open high/critical findings that are new, or whose severity rose since the last alert.
    Returns counts. Safe to run every cycle: an unchanged finding never alerts twice."""
    email_sender = email_sender or default_email_sender()
    findings = conn.execute(
        "SELECT * FROM portfolio_findings WHERE org_id = %s AND status = 'open' "
        "AND severity = ANY(%s) ORDER BY created_at",
        (org_id, list(ALERT_SEVERITIES)),
    ).fetchall()
    if not findings:
        return {"new": 0, "worse": 0}

    previous = {
        r["alert_key"]: r["severity"]
        for r in conn.execute(
            "SELECT alert_key, severity FROM attention_alerts WHERE org_id = %s", (org_id,)
        ).fetchall()
    }
    members, readers_by_finding = members_who_can_see(conn, org_id, [("finding", str(f["id"])) for f in findings])
    counts = {"new": 0, "worse": 0}
    for row in findings:
        finding = dict(row)
        key = alert_key(finding)
        before = previous.get(key)
        if before is not None and _RANK[finding["severity"]] <= _RANK.get(before, 0):
            continue
        worse = before is not None
        headline = finding["headline"]
        if finding["finding_type"] == "contradiction":
            headline = contradiction_headline(conn, org_id, finding) or headline
        title, body = _message(org_id, finding, headline, worse)
        readers = readers_by_finding[("finding", str(finding["id"]))]
        notification = None
        if len(readers) == len(members):
            project_ids = finding.get("affected_project_ids") or []
            notification = conn.execute(
                "INSERT INTO notifications (org_id, project_id, kind, title, body) "
                "VALUES (%s, %s, 'attention_alert', %s, %s) RETURNING id",
                (org_id, project_ids[0] if len(project_ids) == 1 else None, title, body),
            ).fetchone()
        conn.execute(
            """
            INSERT INTO attention_alerts (org_id, alert_key, severity, finding_id, notification_id)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (org_id, alert_key) DO UPDATE
              SET severity = EXCLUDED.severity, finding_id = EXCLUDED.finding_id,
                  notification_id = EXCLUDED.notification_id, last_alerted_at = now()
            """,
            (org_id, key, finding["severity"], finding["id"], notification["id"] if notification else None),
        )
        previous[key] = finding["severity"]
        if readers:
            email_sender.send([m["email"] for m in readers], title, body)
        counts["worse" if worse else "new"] += 1
    return counts
