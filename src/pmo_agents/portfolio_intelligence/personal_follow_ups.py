"""A person schedules their next review; due time never resolves the underlying work."""
import json
from datetime import datetime, timezone

from pmo_agents.decisions import create_decision


def schedule(conn, org_id, user_id, item_type, item_id, review_at, reason):
    from pmo_agents.portfolio_intelligence.attention_view import AttentionView
    from pmo_agents.portfolio_intelligence.evidence_chain import source_links
    if review_at.tzinfo is None or review_at <= datetime.now(timezone.utc):
        raise ValueError('Choose a future review time.')
    if not reason.strip() or len(reason) > 2000:
        raise ValueError('Give a review reason of 1–2000 characters.')
    with conn.transaction():
        conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', ('personal-review:' + org_id + ':' + user_id,))
        item = AttentionView.for_member(conn, org_id, user_id).item(item_type, item_id)
        if item is None:
            raise ValueError('Item is unavailable.')
        links = source_links(conn, org_id, [(item_type, item_id)])[(item_type, item_id)]
        if any(link.ref.get('follow_up_review_id') for link in links):
            raise ValueError('Complete this review and schedule the next one from the original item.')
        previous = conn.execute("SELECT id FROM follow_up_reviews WHERE org_id = %s AND requested_by_user_id = %s "
                                "AND entity_type = %s AND entity_id = %s AND status IN ('scheduled', 'due')",
                                (org_id, user_id, item_type, item_id)).fetchone()
        if previous:
            raise ValueError('An active review is already scheduled for this item. Cancel it before scheduling another.')
        refs = [link.ref for link in links]
        projects = [p['id'] for p in item['projects']]
        row = conn.execute("INSERT INTO follow_up_reviews (org_id, project_id, entity_type, entity_id, review_at, reason, "
                           "evidence_refs, created_by, requested_by_user_id, is_personal, context_project_ids) "
                           "VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, true, %s::jsonb) RETURNING id",
                           (org_id, projects[0] if projects else None, item_type, item_id, review_at, reason.strip(),
                            json.dumps(refs), user_id, user_id, json.dumps(projects))).fetchone()
        return str(row['id'])


def active_for_item(conn, org_id, user_id, item_type, item_id):
    return [dict(r) for r in conn.execute("SELECT id, review_at, reason, status FROM follow_up_reviews WHERE org_id = %s "
                "AND requested_by_user_id = %s AND entity_type = %s AND entity_id = %s AND status IN ('scheduled', 'due') "
                "ORDER BY review_at", (org_id, user_id, item_type, item_id)).fetchall()]


def promote_due(conn, org_id, now=None):
    from pmo_agents.follow_ups import fetch_due_follow_ups
    now = now or datetime.now(timezone.utc)
    with conn.transaction():
        conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', ('portfolio-findings:' + org_id,))
        fetch_due_follow_ups(conn, now, org_id=org_id)
        rows = conn.execute("SELECT * FROM follow_up_reviews WHERE org_id = %s AND is_personal AND status = 'due'", (org_id,)).fetchall()
        created = 0
        for row in rows:
            ref = {'follow_up_review_id': str(row['id'])}
            if conn.execute('SELECT 1 FROM portfolio_findings WHERE org_id = %s AND evidence_refs @> %s::jsonb',
                            (org_id, json.dumps([ref]))).fetchone():
                continue
            conn.execute("INSERT INTO portfolio_findings (org_id, finding_type, severity, headline, explanation, "
                         "affected_project_ids, evidence_refs, suggested_action, decision_deadline) "
                         "VALUES (%s, 'outcome_follow_up', 'medium', 'Your scheduled review is due', %s, %s::jsonb, %s::jsonb, %s, %s)",
                         (org_id, row['reason'], json.dumps(row['context_project_ids']), json.dumps([ref] + row['evidence_refs']),
                          'Review the original item and record what you found.', row['review_at']))
            created += 1
        from pmo_agents.portfolio_intelligence import shared_follow_ups
        return created + shared_follow_ups.promote_due(conn, org_id, now)


def finish(conn, org_id, user_id, review_id, status, note):
    if status not in ('completed', 'cancelled') or not note.strip() or len(note) > 2000:
        raise ValueError('Describe the result or cancellation reason (1–2000 characters).')
    with conn.transaction():
        row = conn.execute("SELECT f.*, u.email FROM follow_up_reviews f JOIN users u ON u.id = f.requested_by_user_id "
                           "JOIN user_orgs uo ON uo.org_id = f.org_id AND uo.user_id = u.id "
                           "WHERE f.org_id = %s AND f.id = %s AND f.requested_by_user_id = %s AND f.is_personal "
                           "AND f.status IN ('scheduled', 'due') FOR UPDATE OF f", (org_id, review_id, user_id)).fetchone()
        if not row:
            raise ValueError('Review is unavailable.')
        # Cancellation remains available after source revocation; it changes only one's own reminder.
        if status == 'completed':
            from pmo_agents.portfolio_intelligence.attention_view import AttentionView
            if AttentionView.for_member(conn, org_id, user_id).item(row['entity_type'], str(row['entity_id'])) is None:
                raise ValueError('The original item is unavailable.')
            from pmo_agents.source_access import can_read_messages
            mids = [str(r.get('message_id') or r['inbox_message_id']) for r in row['evidence_refs']
                    if r.get('message_id') or r.get('inbox_message_id')]
            if not can_read_messages(conn, org_id, user_id, mids):
                raise ValueError('Supporting evidence is unavailable.')
        conn.execute('UPDATE follow_up_reviews SET status = %s, completed_at = now() WHERE id = %s', (status, review_id))
        refs = [{'follow_up_review_id': review_id}] + row['evidence_refs']
        create_decision(conn, org_id=org_id, project_id=str(row['project_id']) if row['project_id'] else None,
                        actor=row['email'], rationale=note.strip(), decision_text=f'Personal review {status}: {row["reason"]}',
                        evidence_refs=refs)
        conn.execute("UPDATE portfolio_findings SET status = %s, resolved_at = now(), reviewed_at = now(), reviewed_by = %s WHERE org_id = %s AND evidence_refs @> %s::jsonb",
                     ('resolved' if status == 'completed' else 'dismissed', row['email'], org_id, json.dumps([{'follow_up_review_id': review_id}])))


def active_metadata(conn, org_id, user_id):
    """Own reminder dates/IDs only: cancellation stays reachable after source access is revoked."""
    return [dict(r) for r in conn.execute(
        "SELECT id, review_at, status FROM follow_up_reviews WHERE org_id = %s AND requested_by_user_id = %s "
        "AND is_personal AND status IN ('scheduled', 'due') ORDER BY review_at LIMIT 50", (org_id, user_id)).fetchall()]
