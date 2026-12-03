"""Bounded organization-level calibration from final human Execution Graph reviews.

This never changes relationship status, stored confidence, permissions or source facts. It only
provides a small explainable ranking adjustment after enough verified/rejected examples exist.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

MIN_REVIEWS = 8
LOOKBACK_DAYS = 180


def graph_review_stats(conn, org_id: str, keep=None, *, now: datetime | None = None) -> dict[str, dict]:
    """Review statistics, optionally restricted to proposals the current viewer may see.

    Product ranking always supplies `keep` from AttentionView. The optional form is retained for
    pure detector tests and administrative diagnostics that are already operating with full access.
    """
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=LOOKBACK_DAYS)
    rows = conn.execute(
        """SELECT eg.relationship_type, eg.status, eg.reviewed_at, scp.id AS proposal_id
           FROM execution_graph_relationships eg
           JOIN state_change_proposals scp
             ON scp.org_id = eg.org_id
            AND scp.target_type = 'execution_relationship'
            AND scp.target_id = eg.id
            AND scp.field_name = 'create'
           WHERE eg.org_id = %s
             AND eg.status IN ('verified', 'rejected')
             AND eg.reviewed_at IS NOT NULL
             AND eg.reviewed_at >= %s
           ORDER BY eg.reviewed_at DESC, eg.id
           LIMIT 1000""",
        (org_id, cutoff),
    ).fetchall()
    if keep is not None and rows:
        visible = keep([('proposal', str(row['proposal_id'])) for row in rows])
        rows = [
            row for row in rows
            if ('proposal', str(row['proposal_id'])) in visible
        ]

    grouped: dict[str, dict] = {}
    for row in rows:
        stats = grouped.setdefault(
            str(row['relationship_type']),
            {'reviewed': 0, 'accepted': 0, 'acceptance_rate': None},
        )
        stats['reviewed'] += 1
        if row['status'] == 'verified':
            stats['accepted'] += 1
    for stats in grouped.values():
        stats['acceptance_rate'] = stats['accepted'] / stats['reviewed'] if stats['reviewed'] else None
    return grouped


def _adjustment(rate: float | None, reviewed: int) -> int:
    """Conservative ordinal bands: at most +/-2 after at least eight final reviews."""
    if rate is None or reviewed < MIN_REVIEWS:
        return 0
    if rate >= .80:
        return 2
    if rate >= .65:
        return 1
    if rate <= .20:
        return -2
    if rate <= .35:
        return -1
    return 0


def adjustments(conn, org_id: str, keep=None, *, now: datetime | None = None) -> dict[str, int]:
    out = {}
    for relationship_type, stats in graph_review_stats(conn, org_id, keep, now=now).items():
        points = _adjustment(stats['acceptance_rate'], stats['reviewed'])
        if points:
            out[f'possible_connection:{relationship_type}'] = points
    return out
