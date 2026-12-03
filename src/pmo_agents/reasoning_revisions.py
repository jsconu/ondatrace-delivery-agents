"""Cheap reuse checks; permission/content changes are transactional invalidations.

At most 1,024 revision buckets per organization, with no organization-wide lock.
Separate concurrent transactions normally update different buckets. A snapshot
ignores only our own resulting writes; any concurrent committed change invalidates
reuse. Bucket collisions retain normal transaction locking and are bounded.
"""
from datetime import datetime, timedelta, timezone

VERSION = 2


def snapshot(conn, org_id):
    # Both values come from ONE statement snapshot. Total detects any committed
    # change; external ignores only this transaction's own resulting writes.
    row = conn.execute("""SELECT count(*) AS buckets, sum(revision)::bigint AS revision,
        sum(CASE WHEN last_transaction=txid_current() THEN last_other_revision ELSE revision END)::bigint AS external
        FROM reasoning_revisions WHERE org_id=%s""", (org_id,)).fetchone()
    return {'revision': row['revision'], 'external': row['external']} if row and row['buckets'] else {'revision': None, 'external': None}


def read(conn, org_id):
    return snapshot(conn, org_id)['revision']


def reusable(previous, revision, now, policy):
    cache = previous.get('reuse') or {}
    if revision is None or cache.get('revision') != revision or cache.get('version') != VERSION or cache.get('policy') != policy:
        return False
    try:
        start = datetime.fromisoformat(cache['from'])
        until = datetime.fromisoformat(cache['until'])
        return start <= now < until
    except (ValueError, KeyError, TypeError):
        return False


def next_boundary(conn, org_id, now):
    """History and outcome-memory eligibility can change without a database write."""
    row = conn.execute('''SELECT min(at) AS at FROM (
        SELECT reviewed_at AS at FROM state_change_proposals WHERE org_id=%s AND reviewed_at>%s
        UNION ALL SELECT COALESCE(decided_at,created_at) FROM decision_records
          WHERE org_id=%s AND COALESCE(decided_at,created_at)>%s
        UNION ALL SELECT occurred_at FROM longitudinal_risk_events WHERE org_id=%s AND occurred_at>%s
        UNION ALL SELECT outcome_checked_at FROM decision_records
          WHERE org_id=%s AND status IN ('active','superseded') AND applied_change <> '{}'::jsonb
            AND outcome_status IN ('improving','achieved','mixed','failed') AND outcome_checked_at>%s
        UNION ALL SELECT COALESCE(decided_at,created_at) + interval '30 days' FROM decision_records
          WHERE org_id=%s AND status IN ('active','superseded') AND applied_change <> '{}'::jsonb
            AND outcome_status='pending' AND COALESCE(decided_at,created_at) + interval '30 days'>%s
        UNION ALL SELECT first_observed_at + interval '30 days' FROM portfolio_findings
          WHERE org_id=%s AND status IN ('open','acknowledged') AND first_observed_at + interval '30 days'>%s
        UNION ALL SELECT review_at FROM follow_up_reviews
          WHERE org_id=%s AND coordination_state IN ('assigned','acknowledged','blocked') AND review_at>%s
        UNION ALL SELECT review_after FROM shared_memory_lessons
          WHERE org_id=%s AND status='active' AND review_after>%s
        ) upcoming''', (org_id,now,org_id,now,org_id,now,org_id,now,org_id,now,org_id,now,org_id,now,org_id,now)).fetchone()
    return row['at'] if row else None


def stamp(revision, now, audience, ran_at, policy, boundary=None):
    until = datetime.combine(now.astimezone(timezone.utc).date() + timedelta(days=1), datetime.min.time(), timezone.utc)
    if boundary is not None:
        until = min(until, boundary)
    if audience != 'org':
        until = min(until, datetime.fromisoformat(ran_at) + timedelta(hours=6))
    return dict(version=VERSION, revision=revision, policy=policy, **{'from': now.isoformat(), 'until': until.isoformat()})
