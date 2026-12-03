"""Pilot usefulness and review effort; self-report is never treated as a verified outcome."""
from __future__ import annotations

from collections import Counter
from statistics import median
from uuid import UUID

from pmo_agents.portfolio_intelligence.attention_view import AttentionView

ASSESSMENTS = {'useful', 'not_useful', 'uncertain'}
FOLLOW_THROUGH = {'pending', 'helped', 'no_change', 'worse'}


def record(conn, org_id, user_id, item_type, item_id, request_id, assessment,
           review_seconds=None, follow_through='pending'):
    item_id, request_id = str(UUID(str(item_id))), str(UUID(str(request_id)))
    if assessment not in ASSESSMENTS or follow_through not in FOLLOW_THROUGH:
        raise ValueError('Choose a supported assessment and follow-through status.')
    if review_seconds is not None and (type(review_seconds) is not int or not 0 <= review_seconds <= 86400):
        raise ValueError('Review time must be a whole number of seconds from 0 to 86400.')
    member = conn.execute('SELECT o.is_pilot FROM user_orgs m JOIN orgs o ON o.id=m.org_id '
                          'WHERE m.org_id=%s AND m.user_id=%s', (org_id,user_id)).fetchone()
    if not member or not member['is_pilot']:
        raise PermissionError('Pilot feedback is unavailable.')
    if item_type not in ('finding','proposal','decision') or AttentionView(conn,org_id,str(user_id)).item(item_type,item_id) is None:
        raise PermissionError('This item is unavailable.')
    conn.execute('''INSERT INTO pilot_review_measurements
        (org_id,user_id,item_type,item_id,request_id,assessment,review_seconds,follow_through)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (org_id,user_id,request_id) DO NOTHING''',
        (org_id,user_id,item_type,item_id,request_id,assessment,review_seconds,follow_through))


def summary(conn, org_id, days=30):
    """Operator-only aggregate export. No source text, titles, user IDs or inferred savings.

    Latest assessment per person/item prevents repeated feedback inflating usefulness.
    Missing times remain unknown; a pending outcome never counts as failure.
    """
    if type(days) is not int or not 1 <= days <= 3660:
        raise ValueError('Choose a reporting window of 1 to 3660 days.')
    rows=conn.execute('''SELECT DISTINCT ON (user_id,item_type,item_id)
        assessment,review_seconds,follow_through FROM pilot_review_measurements
        WHERE org_id=%s AND recorded_at >= now() - (%s * interval '1 day')
        ORDER BY user_id,item_type,item_id,id DESC''',(org_id,days)).fetchall()
    counts=Counter(r['assessment'] for r in rows)
    outcomes=Counter(r['follow_through'] for r in rows)
    seconds=[r['review_seconds'] for r in rows if r['review_seconds'] is not None]
    return dict(days=days,reviewed_person_item_pairs=len(rows),
        assessments={k:counts[k] for k in sorted(ASSESSMENTS)},
        reported_follow_through={k:outcomes[k] for k in sorted(FOLLOW_THROUGH)},
        reviews_with_time=len(seconds),reviews_without_time=len(rows)-len(seconds),
        median_review_seconds=median(seconds) if seconds else None,
        measured_review_seconds=sum(seconds) if seconds else None,
        useful_share=counts['useful']/len(rows) if rows else None,
        baseline_comparison=None,verified_business_value=None,
        interpretation='Self-reported latest assessments, not correctness, causal impact, or verified time savings.')
