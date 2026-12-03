"""Small, personal priority adjustments from explicit usefulness reviews. Never a truth signal."""
from __future__ import annotations

from collections import defaultdict


def enabled(conn, org_id: str, user_id: str) -> bool:
    row = conn.execute('SELECT uo.attention_calibration_enabled AND NOT u.analytics_opt_out AS enabled '
                       'FROM user_orgs uo JOIN users u ON u.id = uo.user_id '
                       'WHERE uo.org_id = %s AND uo.user_id = %s', (org_id, user_id)).fetchone()
    return bool(row and row['enabled'])


def record(conn, org_id: str, user_id: str, item: dict, usefulness: int, *, reason: str | None = None) -> None:
    """Caller supplies a server-built, authorized AttentionView item, never browser-provided kind."""
    if usefulness not in (-1, 1):
        raise ValueError('invalid usefulness')
    if not enabled(conn, org_id, user_id):
        raise ValueError('personal priority learning is disabled')
    if reason is not None and reason not in ('not_a_priority', 'not_relevant'):
        raise ValueError('Only explicit priority/relevance reasons can tune personal ranking.')
    conn.execute('INSERT INTO attention_feedback (org_id, user_id, item_type, item_id, attention_kind, usefulness, feedback_origin, reason) '
                 'VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (org_id, user_id, item_type, item_id) DO UPDATE '
                 'SET attention_kind = EXCLUDED.attention_kind, usefulness = EXCLUDED.usefulness, '
                 'feedback_origin=EXCLUDED.feedback_origin, reason=EXCLUDED.reason, updated_at = now()',
                 (org_id, user_id, item.get('type') or item['detail_type'], item['id'],
                  item.get('calibration_key') or item['kind'], usefulness,
                  'result_report' if reason else 'helpfulness', reason))


def adjustments(conn, org_id: str, user_id: str, keep) -> dict[str, int]:
    if not enabled(conn, org_id, user_id):
        return {}
    rows = conn.execute(
        "SELECT f.* FROM attention_feedback f WHERE f.org_id = %s AND f.user_id = %s "
        "AND f.updated_at >= now() - interval '90 days' AND ("
        "(f.item_type = 'finding' AND EXISTS (SELECT 1 FROM portfolio_findings i WHERE i.org_id = f.org_id AND i.id = f.item_id)) OR "
        "(f.item_type = 'proposal' AND EXISTS (SELECT 1 FROM state_change_proposals i WHERE i.org_id = f.org_id AND i.id = f.item_id)) OR "
        "(f.item_type = 'decision' AND EXISTS (SELECT 1 FROM decision_records i WHERE i.org_id = f.org_id AND i.id = f.item_id))) "
        "ORDER BY f.updated_at DESC, f.item_id LIMIT 500", (org_id, user_id),
    ).fetchall()
    # Recheck evidence and project access every time, so revoked evidence cannot affect even a score.
    visible = keep([(r['item_type'], str(r['item_id'])) for r in rows])
    samples = defaultdict(list)
    for row in rows:
        if (row['item_type'], str(row['item_id'])) in visible:
            samples[row['attention_kind']].append(row['usefulness'])
    return {kind: round(4 * sum(values) / len(values)) for kind, values in samples.items() if len(values) >= 5}


def configure(conn, org_id: str, user_id: str, action: str) -> None:
    if action == 'reset':
        conn.execute('DELETE FROM attention_feedback WHERE org_id = %s AND user_id = %s', (org_id, user_id))
    elif action in ('enable', 'disable'):
        conn.execute('UPDATE user_orgs SET attention_calibration_enabled = %s WHERE org_id = %s AND user_id = %s',
                     (action == 'enable', org_id, user_id))
    else:
        raise ValueError('unknown calibration action')
