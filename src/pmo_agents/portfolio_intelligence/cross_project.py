"""Deterministic cross-project impact propagation.

A finding is genuinely cross-project only when it depends on a relationship between projects.
This module deliberately does not count "Project A is red and Project B is red" as cross-project
intelligence. It propagates source-project risks/issues across explicit relationships.
"""

from __future__ import annotations

import json
from datetime import date, datetime

_SEVERITY_RANK = {"low": 1, "medium": 2, "high": 3, "critical": 4}
# Only these say one project's dates follow another's (also pmo_agents/proposal_impact.py).
_TIMING_LINKS = frozenset({"dependency", "sequence"})
_DONE_MILESTONES = ("done", "complete", "completed", "closed", "cancelled", "canceled")
_MAX_MILESTONES = 3
DATE_CONFLICT_KEY = "target_completion_date"


def fetch_active_relationships(conn, org_id: str) -> list[dict]:
    rows = conn.execute(
        """
        SELECT pr.*, eg.inference_key, eg.identity_key AS graph_identity_key,
               eg.evidence_refs AS graph_evidence_refs, eg.status AS verification_status, sp.project_name AS source_project_name,
               tp.project_name AS target_project_name
        FROM project_relationships pr
        JOIN projects sp ON sp.id = pr.source_project_id
        JOIN projects tp ON tp.id = pr.target_project_id
        LEFT JOIN execution_graph_relationships eg ON eg.id = pr.execution_graph_id AND eg.org_id = pr.org_id
        WHERE pr.org_id = %s AND pr.active AND sp.org_id = pr.org_id AND tp.org_id = pr.org_id
          AND (pr.execution_graph_id IS NULL OR (eg.status = 'verified' AND NOT EXISTS (
            SELECT 1 FROM execution_graph_relationships rejected WHERE rejected.org_id = eg.org_id
            AND rejected.identity_key = eg.identity_key AND rejected.status = 'rejected')))
        ORDER BY pr.created_at
        """,
        (org_id,),
    ).fetchall()
    # Check live support even when called between worker cycles (notably date expiry).
    graph_rows = [r for r in rows if r['execution_graph_id'] is not None]
    live, by_identity = set(), {}
    if graph_rows:
        from pmo_agents.portfolio_intelligence.execution_graph import observe_relationships
        for c in observe_relationships(conn, org_id):
            live.add(c['inference_key'])
            by_identity.setdefault(c['identity_key'], []).append(c)

    def supported(r) -> bool:
        if r['execution_graph_id'] is None or r['inference_key'] in live:
            return True
        # Newer shared evidence on the same link (execution_graph.still_confirmed) keeps it confirmed.
        from pmo_agents.portfolio_intelligence.execution_graph import still_confirmed
        return any(still_confirmed(conn, org_id, r['graph_evidence_refs'], c['evidence_refs'])
                   for c in by_identity.get(r['graph_identity_key'], []))

    return [dict(r) for r in rows if supported(r)]


def derive_cross_project_findings(conn, org_id: str) -> list[dict]:
    relationships = fetch_active_relationships(conn, org_id)
    findings = []
    for rel in relationships:
        source_id = str(rel["source_project_id"])
        target_id = str(rel["target_project_id"])
        risks = conn.execute(
            "SELECT risk_key, risk_description, severity, suggested_action, evidence FROM risk_register "
            "WHERE project_id = %s AND still_open = true",
            (source_id,),
        ).fetchall()
        issues = conn.execute(
            "SELECT issue_key, issue_description, severity, suggested_action, evidence FROM issue_log "
            "WHERE project_id = %s AND status = 'open'",
            (source_id,),
        ).fetchall()
        candidates = [
            {
                "kind": "risk",
                "key": r["risk_key"],
                "description": r["risk_description"],
                "severity": r["severity"],
                "suggested_action": r["suggested_action"],
                "evidence": r["evidence"],
            }
            for r in risks
        ] + [
            {
                "kind": "issue",
                "key": i["issue_key"],
                "description": i["issue_description"],
                "severity": i["severity"],
                "suggested_action": i["suggested_action"],
                "evidence": i["evidence"],
            }
            for i in issues
        ]
        for candidate in candidates:
            if _SEVERITY_RANK.get(candidate["severity"], 0) < 2:
                continue
            findings.append(
                {
                    "finding_type": "cross_project_impact",
                    "severity": candidate["severity"],
                    "headline": (
                        f"{rel['source_project_name']} may affect {rel['target_project_name']}"
                    ),
                    "explanation": (
                        f"{candidate['description']} The projects are linked by "
                        f"{rel['relationship_type'].replace('_', ' ')}"
                        + (f": {rel['description']}." if rel.get("description") else ".")
                    ),
                    "affected_project_ids": [source_id, target_id],
                    "evidence_refs": [
                        {
                            "kind": candidate["kind"],
                            "project_id": source_id,
                            "key": candidate["key"],
                        },
                        {
                            "kind": "project_relationship",
                            "relationship_id": str(rel["id"]),
                        },
                    ] + list(candidate["evidence"] or []) + list(rel["evidence_refs"] or []),
                    "suggested_action": candidate.get("suggested_action"),
                    "confidence": rel.get("confidence"),
                }
            )
    findings += _date_conflicts(conn, org_id, relationships)
    from pmo_agents.portfolio_intelligence.industry_graph import derive_findings
    return findings + derive_findings(conn, org_id, relationships)


def _as_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def _say_date(value: date) -> str:
    return f"{value:%b} {value.day}, {value.year}"


def _date_conflicts(conn, org_id: str, relationships: list[dict]) -> list[dict]:
    """Dates that already disagree across a timing link, with no proposal needed (PMO-01).

    For each active dependency/sequence link (source = the project waited on), the downstream project's target date,
    or any of its open milestones, falling before the upstream project's target date is a conflict to look at. One
    hop only: a longer chain shows up as conflicts on each link. Closed projects and missing dates are skipped. Like
    proposal_impact, it compares dates only; a link doesn't say which dates truly depend on each other.
    """
    out = []
    for rel in relationships:
        if rel["relationship_type"] not in _TIMING_LINKS:
            continue
        up = conn.execute("SELECT target_completion_date, status FROM projects WHERE id = %s AND org_id = %s",
                          (rel["source_project_id"], org_id)).fetchone()
        down = conn.execute("SELECT id, target_completion_date, status FROM projects WHERE id = %s AND org_id = %s",
                            (rel["target_project_id"], org_id)).fetchone()
        if up is None or down is None or "closed" in (up["status"], down["status"]):
            continue
        up_date = _as_date(up["target_completion_date"])
        if up_date is None:
            continue
        down_date = _as_date(down["target_completion_date"])
        project_early = down_date is not None and down_date < up_date
        milestones = [
            (m["name"], _as_date(m["target_date"])) for m in conn.execute(
                "SELECT name, target_date FROM project_milestones WHERE project_id = %s AND target_date IS NOT NULL "
                "AND target_date < %s AND lower(coalesce(status, '')) <> ALL(%s) ORDER BY target_date, name",
                (down["id"], up_date, list(_DONE_MILESTONES))).fetchall()]
        if not project_early and not milestones:
            continue
        upstream, downstream = rel["source_project_name"], rel["target_project_name"]
        link = rel["relationship_type"].replace("_", " ") + (f" ({rel['description'].rstrip('.')})" if rel.get("description") else "")
        parts = [f"{upstream} is due {_say_date(up_date)}, and {downstream} is linked to it by {link}."]
        if project_early:
            parts.append(f"{downstream} itself is due {_say_date(down_date)}, {(up_date - down_date).days} days earlier.")
        if milestones:
            shown = ", ".join(f"{name} ({_say_date(when)})" for name, when in milestones[:_MAX_MILESTONES])
            more = len(milestones) - _MAX_MILESTONES
            parts.append(f"Open milestones due before then: {shown}" + (f" and {more} more." if more > 0 else "."))
        parts.append("A link doesn't say which dates truly depend on each other; nothing has been changed.")
        out.append({
            "finding_type": "cross_project_impact",
            "severity": "high" if project_early else "medium",
            "headline": (f"{downstream} is due before {upstream}, which it waits on" if project_early
                         else f"{downstream} has milestones due before {upstream} finishes"),
            "explanation": " ".join(parts),
            "affected_project_ids": [str(rel["source_project_id"]), str(rel["target_project_id"])],
            # The marker leads, so the finding keeps its identity when either date moves (_identity).
            "evidence_refs": [
                {"kind": "date_conflict", "project_id": str(rel["source_project_id"]), "key": DATE_CONFLICT_KEY},
                {"kind": "project_relationship", "relationship_id": str(rel["id"])},
            ] + list(rel["evidence_refs"] or []),
            "suggested_action": (f"Ask both owners whether {downstream}'s dates really wait on {upstream}; then move one "
                                 "date or record why they don't."),
            "confidence": rel.get("confidence"),
        })
    return out


def _identity(refs):
    # Derived findings lead with their direct source marker and propagation relationship.
    # Later refs are supporting evidence, which can itself cite other risks/relationships.
    # Including those in identity would reopen a dismissed finding whenever evidence changes.
    refs = [r for r in (refs or []) if isinstance(r, dict)]
    source = next((r for r in refs if r.get('kind') in ('risk', 'issue', 'date_conflict', 'industry_impact')), None)
    relationship = next((r for r in refs if r.get('kind') == 'project_relationship'), None)
    if not source or not relationship or not relationship.get('relationship_id'):
        return None
    if source['kind'] == 'industry_impact':
        if not source.get('industry_impact_id'):
            return None
        anchor = dict(kind='industry_impact', industry_impact_id=source['industry_impact_id'])
    else:
        if not source.get('project_id') or not source.get('key'):
            return None
        anchor = {key: source[key] for key in ('kind', 'project_id', 'key')}
    return json.dumps([anchor, {'relationship_id': relationship['relationship_id']}], sort_keys=True)


def refresh_cross_project_findings(conn, org_id: str, *, discover: bool = True) -> int:
    """Keep findings stable across refreshes. Silence is not evidence of resolution (ADR-0004)."""
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ('portfolio-findings:' + org_id,))
        if discover:
            from pmo_agents.portfolio_intelligence.execution_graph import refresh_execution_graph
            refresh_execution_graph(conn, org_id)
        from pmo_agents.pilot_scope import available
        if available("industry_watch", conn, org_id):
            from pmo_agents.portfolio_intelligence.industry_graph import refresh_industry_impacts
            refresh_industry_impacts(conn, org_id)
        current = derive_cross_project_findings(conn, org_id)
        # Reuse older explicit-relationship findings too, without a data migration or new IDs.
        previous = conn.execute(
            "SELECT id, evidence_refs FROM portfolio_findings WHERE org_id = %s "
            "AND finding_type = 'cross_project_impact' ORDER BY first_observed_at DESC, id", (org_id,),
        ).fetchall()
        existing = {}
        for row in previous:
            identity = _identity(row['evidence_refs'])
            if identity is not None:
                existing.setdefault(identity, row)
        conn.execute(
            "UPDATE portfolio_findings SET currently_supported = false "
            "WHERE org_id = %s AND finding_type = 'cross_project_impact'", (org_id,),
        )
        for f in current:
            key = _identity(f['evidence_refs'])
            if key is None:
                raise ValueError('A propagated finding needs a direct source and relationship')
            if key in existing:
                refs = list(existing[key]['evidence_refs'])
                refs += [r for r in f['evidence_refs'] if r not in refs]
                conn.execute(
                    "UPDATE portfolio_findings SET last_observed_at = now(), currently_supported = true, "
                    "severity = %s, headline = %s, explanation = %s, suggested_action = %s, confidence = %s, evidence_refs = %s::jsonb "
                    "WHERE id = %s AND org_id = %s",
                    (f['severity'], f['headline'], f['explanation'], f.get('suggested_action'),
                     f.get('confidence'), json.dumps(refs), existing[key]['id'], org_id),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO portfolio_findings (
                      org_id, finding_type, severity, headline, explanation, affected_project_ids,
                      evidence_refs, suggested_action, confidence
                    )
                    VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s)
                    """,
                    (org_id, f['finding_type'], f['severity'], f['headline'], f['explanation'],
                     json.dumps(f['affected_project_ids']), json.dumps(f['evidence_refs']),
                     f.get('suggested_action'), f.get('confidence')),
                )
        from pmo_agents.portfolio_intelligence.decision_diffusion import refresh_decision_impacts
        refresh_decision_impacts(conn, org_id)
    return len(current)
