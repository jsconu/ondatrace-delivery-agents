"""Viewer-bound history of inferred facts. Never authorizes state or actions.

Stored revisions are historical interpretations, not current agreements. Current
membership, project scope, source audience AND source version govern every read.
"""
from pmo_agents.portfolio_intelligence.longitudinal_memory import _viewer_scope
from pmo_agents.source_access import can_see, evidence_readers


def read_history(conn, org_id: str, user_id: str, fact_id: str) -> list[dict]:
    scope = _viewer_scope(conn, org_id, user_id)
    if scope == set():
        return []
    rows = conn.execute(
        'SELECT * FROM portfolio_fact_revisions WHERE org_id=%s AND fact_id=%s ORDER BY id',
        (org_id, fact_id),
    ).fetchall()
    result = []
    for row in rows:
        snapshot = row['snapshot']
        if snapshot['audience'] not in ('org', str(user_id)):
            continue
        projects = set(snapshot.get('project_ids') or [])
        if scope is not None and (not projects or not projects <= scope):
            continue
        refs = snapshot.get('evidence_refs') or []
        versions = row['source_versions']
        # Unknown/unversioned evidence cannot establish a safe historical view.
        if not refs or not versions or not can_see(evidence_readers(conn, org_id, refs), user_id):
            continue
        current = {str(r['id']): r['version'] for r in conn.execute(
            'SELECT id,md5(body) AS version FROM inbox_messages WHERE org_id=%s AND id=ANY(%s::uuid[])',
            (org_id, list(versions)),
        ).fetchall()}
        if current != versions:
            continue
        result.append({'revision_id': row['id'], 'recorded_at': row['recorded_at'],
                       'event': row['event'], 'interpretation': 'inference', **snapshot})
    return result
