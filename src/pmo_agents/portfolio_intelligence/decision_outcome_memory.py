"""Viewer-scoped longitudinal memory over recorded decision outcomes.

This module summarizes typed approved changes that later received explicit outcome tracking.
It never infers that a decision caused an outcome. Current evidence permissions govern historical
reads, and all qualifying visible history contributes to cohort calculations.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from hashlib import sha256
import json

from pmo_agents.portfolio_intelligence.evidence_chain import item_readers
from pmo_agents.source_access import can_see

BATCH_SIZE = 250
FINAL_OUTCOMES = {"improving", "achieved", "mixed", "failed"}


def _key(kind: str, values: list[str]) -> str:
    payload = json.dumps(["decision-outcome-memory-v2", kind, sorted(values)], separators=(",", ":"))
    return sha256(payload.encode("utf-8")).hexdigest()


def build_decision_outcome_memory(
    conn, org_id: str, viewer_user_id: str, scope, project_id: str | None, as_of,
) -> dict:
    after_time, after_id = None, None
    cohorts = defaultdict(list)
    recent = []
    visible_outcome_count = 0
    stale_pending = []

    while True:
        rows = conn.execute(
            """SELECT d.id,d.project_id,d.decision_text,d.status,d.applied_change,
                      d.outcome_status,d.outcome_summary,d.outcome_checked_at,d.evidence_refs,d.outcome_evidence,
                      COALESCE(d.decided_at,d.created_at) AS decided_at,p.project_name
               FROM decision_records d
               JOIN projects p ON p.id=d.project_id AND p.org_id=d.org_id
               WHERE d.org_id=%s AND d.status IN ('active','superseded')
                 AND d.applied_change <> '{}'::jsonb
                 AND COALESCE(d.decided_at,d.created_at) <= %s
                 AND (%s OR d.project_id=ANY(%s::uuid[]))
                 AND (%s::uuid IS NULL OR d.project_id=%s::uuid)
                 AND (%s::timestamptz IS NULL OR
                      (COALESCE(d.outcome_checked_at,d.decided_at,d.created_at),d.id)>
                      (%s::timestamptz,%s::uuid))
               ORDER BY COALESCE(d.outcome_checked_at,d.decided_at,d.created_at),d.id
               LIMIT %s""",
            (
                org_id, as_of, scope is None, sorted(scope or []), project_id, project_id,
                after_time, after_time, after_id, BATCH_SIZE,
            ),
        ).fetchall()
        if not rows:
            break
        after_time = rows[-1]["outcome_checked_at"] or rows[-1]["decided_at"]
        after_id = rows[-1]["id"]

        items = [("decision", str(r["id"])) for r in rows]
        readers = item_readers(conn, org_id, items)
        for row in rows:
            did = str(row["id"])
            if not can_see(readers.get(("decision", did), frozenset()), viewer_user_id):
                continue
            change = row["applied_change"] or {}
            target_type = change.get("target_type")
            field = change.get("field")
            if not target_type or not field:
                continue

            outcome = row["outcome_status"]
            base = {
                "decision_id": did,
                "project_id": str(row["project_id"]),
                "project_name": row["project_name"],
                "decision_text": row["decision_text"],
                "target_type": target_type,
                "field": field,
                "outcome_status": outcome,
                "outcome_summary": row["outcome_summary"],
                "decided_at": row["decided_at"],
                "outcome_checked_at": row["outcome_checked_at"],
                # Identity alone cannot detect record_outcome's in-place corrections.
                # Store a fingerprint, not another copy of source/evidence content.
                "support_revision": sha256(json.dumps({
                    "id": did, "change": change, "status": outcome,
                    "summary": row["outcome_summary"], "checked_at": row["outcome_checked_at"],
                    "evidence": row.get("evidence_refs"), "outcome_evidence": row.get("outcome_evidence"),
                }, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest(),
            }
            if outcome in FINAL_OUTCOMES and row["outcome_checked_at"] and row["outcome_checked_at"] <= as_of:
                visible_outcome_count += 1
                cohorts[(target_type, field)].append(base)
                recent.append(base)
            elif outcome == "pending" and (as_of - row["decided_at"]).days >= 30:
                stale_pending.append({
                    **base,
                    "age_days": max(0, (as_of - row["decided_at"]).days),
                })

    patterns = []
    for (target_type, field), rows in cohorts.items():
        projects = {r["project_id"]: r["project_name"] for r in rows}
        first = min(r["outcome_checked_at"] for r in rows)
        last = max(r["outcome_checked_at"] for r in rows)
        span_days = max(0, (last - first).days)
        if len(rows) < 3 or len(projects) < 2 or span_days < 60:
            continue
        counts = Counter(r["outcome_status"] for r in rows)
        support_revisions = [r["support_revision"] for r in rows]
        patterns.append({
            "key": _key(f"{target_type}:{field}", support_revisions),
            "kind": "decision_outcome_cohort",
            "target_type": target_type,
            "field": field,
            "sample_count": len(rows),
            "project_count": len(projects),
            "projects": [{"id": pid, "name": name} for pid, name in sorted(projects.items())],
            "outcomes": {name: counts.get(name, 0) for name in sorted(FINAL_OUTCOMES)},
            "first_outcome_at": first,
            "last_outcome_at": last,
            "span_days": span_days,
            "status": "observation",
            "confidence_rationale": (
                "This is the recorded outcome mix for the same typed approved change across "
                "visible projects. It does not establish that the decision caused those outcomes."
            ),
            "citations": sorted(rows, key=lambda r: (r["outcome_checked_at"], r["decision_id"]))[-8:],
        })
    patterns.sort(key=lambda p: (p["last_outcome_at"], p["key"]), reverse=True)
    recent.sort(key=lambda r: (r["outcome_checked_at"], r["decision_id"]), reverse=True)
    stale_pending.sort(key=lambda r: (r["age_days"], r["decision_id"]), reverse=True)
    return {
        "patterns": patterns,
        "recent": recent[:50],
        "outcome_count": visible_outcome_count,
        "stale_pending": stale_pending[:50],
        "stale_pending_count": len(stale_pending),
    }
