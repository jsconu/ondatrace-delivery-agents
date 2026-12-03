"""Decision outcome tracking.

A recommendation is not success. This module records what Ondatrace expected to change after a
decision and what later evidence says actually happened.
"""

from __future__ import annotations

import json


VALID_OUTCOMES = {"pending", "improving", "achieved", "mixed", "failed"}


def start_outcome_tracking(conn, decision_id: str, expected_outcome: dict) -> None:
    conn.execute(
        """
        UPDATE decision_records
        SET outcome_status = 'pending', expected_outcome = %s::jsonb, outcome_checked_at = NULL,
            outcome_summary = NULL, outcome_evidence = '[]'::jsonb
        WHERE id = %s
        """,
        (json.dumps(expected_outcome), decision_id),
    )


def record_outcome(
    conn,
    decision_id: str,
    *,
    outcome_status: str,
    summary: str,
    evidence: list,
) -> dict:
    if outcome_status not in VALID_OUTCOMES:
        raise ValueError("invalid outcome status")
    row = conn.execute(
        """
        UPDATE decision_records
        SET outcome_status = %s, outcome_summary = %s, outcome_evidence = %s::jsonb,
            outcome_checked_at = now()
        WHERE id = %s
        RETURNING *
        """,
        (outcome_status, summary, json.dumps(evidence), decision_id),
    ).fetchone()
    if row is None:
        raise ValueError("decision not found")
    return dict(row)
