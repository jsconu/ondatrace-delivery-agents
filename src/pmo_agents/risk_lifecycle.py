"""Explicit risk lifecycle.

Detector output can observe a risk, but detector silence cannot resolve one. A previously active
risk that is no longer observed moves to needs_confirmation. Resolution requires explicit evidence
and a named resolver.
"""

from __future__ import annotations

import hashlib
import json


EVENT_TYPES = {
    'opened', 'reobserved', 'needs_confirmation', 'reopened', 'severity_changed', 'resolved',
}


def evidence_fingerprint(evidence) -> str | None:
    """Stable digest for change detection without copying source text into longitudinal storage."""
    if not evidence:
        return None
    raw = json.dumps(evidence, sort_keys=True, separators=(',', ':'), default=str)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def record_risk_event(
    conn, project_id: str, risk_id: str, risk_key: str, event_type: str, *,
    severity: str | None = None, evidence=None, occurred_at=None,
) -> None:
    if event_type not in EVENT_TYPES:
        raise ValueError('invalid risk lifecycle event')
    org = conn.execute('SELECT org_id FROM projects WHERE id=%s', (project_id,)).fetchone()
    if org is None:
        raise ValueError('project not found')
    conn.execute(
        """INSERT INTO longitudinal_risk_events
           (org_id,project_id,risk_id,risk_key,event_type,severity,evidence_fingerprint,occurred_at)
           VALUES (%s,%s,%s,%s,%s,%s,%s,COALESCE(%s,clock_timestamp()))""",
        (org['org_id'], project_id, risk_id, risk_key, event_type, severity,
         evidence_fingerprint(evidence), occurred_at),
    )


def mark_risk_observed(conn, project_id: str, risk_key: str) -> None:
    before = conn.execute(
        "SELECT id,lifecycle_status,severity,evidence FROM risk_register "
        "WHERE project_id=%s AND risk_key=%s", (project_id, risk_key),
    ).fetchone()
    row = conn.execute(
        """
        UPDATE risk_register
        SET lifecycle_status = 'active', still_open = true, last_observed_at = now()
        WHERE project_id = %s AND risk_key = %s
        RETURNING id,severity,evidence
        """,
        (project_id, risk_key),
    ).fetchone()
    if row and before and before['lifecycle_status'] != 'active':
        event = 'reopened' if before['lifecycle_status'] in ('resolved','dismissed') else 'reobserved'
        record_risk_event(
            conn, project_id, str(row['id']), risk_key, event,
            severity=row['severity'], evidence=row['evidence'],
        )


def mark_risk_needs_confirmation(conn, project_id: str, risk_key: str) -> None:
    row = conn.execute(
        """
        UPDATE risk_register
        SET lifecycle_status = 'needs_confirmation', still_open = true
        WHERE project_id = %s AND risk_key = %s
          AND lifecycle_status = 'active'
        RETURNING id,severity,evidence
        """,
        (project_id, risk_key),
    ).fetchone()
    if row:
        record_risk_event(
            conn, project_id, str(row['id']), risk_key, 'needs_confirmation',
            severity=row['severity'], evidence=row['evidence'],
        )


def resolve_risk(
    conn,
    project_id: str,
    risk_key: str,
    *,
    resolution_evidence: list,
    resolved_by: str,
) -> dict:
    if not resolution_evidence:
        raise ValueError("resolution_evidence is required")
    row = conn.execute(
        """
        UPDATE risk_register
        SET lifecycle_status = 'resolved', still_open = false,
            resolution_evidence = %s::jsonb, resolved_at = now(), resolved_by = %s
        WHERE project_id = %s AND risk_key = %s
          AND lifecycle_status IN ('active', 'needs_confirmation')
        RETURNING *
        """,
        (json.dumps(resolution_evidence), resolved_by, project_id, risk_key),
    ).fetchone()
    if row is None:
        raise ValueError("open risk not found")
    record_risk_event(
        conn, project_id, str(row['id']), risk_key, 'resolved',
        severity=row['severity'], evidence=resolution_evidence,
    )
    return dict(row)
