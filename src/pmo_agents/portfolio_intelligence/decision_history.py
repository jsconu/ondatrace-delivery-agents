"""Permission-aware decision history: decision -> sources -> downstream follow-through -> outcome.

This is a read model, not another system of record. It never changes project state and uses the same
evidence audience intersection as Today before returning a row.
"""
from __future__ import annotations

from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.portfolio_intelligence.evidence_chain import item_readers, source_links
from pmo_agents.source_access import can_see


def _source_names(conn, org_id: str, decision_ids: list[str]) -> dict[str, list[str]]:
    if not decision_ids:
        return {}
    items = [('decision', decision_id) for decision_id in decision_ids]
    links = source_links(conn, org_id, items)
    message_ids = sorted({
        link.message_id for values in links.values() for link in values if link.message_id
    })
    messages = {}
    if message_ids:
        rows = conn.execute(
            "SELECT id, source FROM inbox_messages WHERE org_id = %s AND id = ANY(%s::uuid[])",
            (org_id, message_ids),
        ).fetchall()
        messages = {str(row['id']): row['source'] for row in rows}
    result = {}
    for item, values in links.items():
        names = []
        for link in values:
            source = messages.get(link.message_id) if link.message_id else link.ref.get('source')
            source = str(source or '').strip()
            if source and source not in names:
                names.append(source)
        result[item[1]] = names
    return result


def list_visible_decisions(conn, org_id: str, user_id: str, limit: int = 100) -> list[dict]:
    """Recent decisions visible to this member, with permission-filtered follow-through aggregates.

    Evidence access is checked before any row or aggregate is returned. Project-scoped members only
    receive decisions and impact counts in their Today scope. A hidden downstream finding contributes
    neither its name nor even one count to this page.
    """
    limit = max(1, min(int(limit), 200))
    scope = AttentionView.for_member(conn, org_id, user_id).only_projects
    rows = conn.execute(
        """SELECT d.*, p.project_name
           FROM decision_records d
           LEFT JOIN projects p ON p.id = d.project_id AND p.org_id = d.org_id
           WHERE d.org_id = %s
             AND d.status IN ('active', 'superseded', 'withdrawn')
             AND (%s OR d.project_id = ANY(%s::uuid[]))
           ORDER BY COALESCE(d.decided_at, d.created_at) DESC, d.id DESC
           LIMIT %s""",
        (org_id, scope is None, sorted(scope or []), limit),
    ).fetchall()
    if not rows:
        return []

    decision_items = [('decision', str(row['id'])) for row in rows]
    readers = item_readers(conn, org_id, decision_items)
    visible_decisions = {
        item for item, audience in readers.items() if can_see(audience, str(user_id))
    }
    visible_ids = [item_id for kind, item_id in visible_decisions if kind == 'decision']
    source_names = _source_names(conn, org_id, visible_ids)

    counts = {decision_id: {'current_impact_count': 0, 'divergent_count': 0, 'review_count': 0}
              for decision_id in visible_ids}
    if visible_ids:
        findings = conn.execute(
            """SELECT id, affected_project_ids, evidence_refs
               FROM portfolio_findings
               WHERE org_id = %s AND finding_type = 'outcome_follow_up'
                 AND currently_supported""",
            (org_id,),
        ).fetchall()
        impact_by_finding = {}
        for finding in findings:
            if scope is not None:
                affected = {str(pid) for pid in (finding['affected_project_ids'] or [])}
                if not (affected & scope):
                    continue
            impact_id = next((
                str(ref['decision_impact_id']) for ref in (finding['evidence_refs'] or [])
                if isinstance(ref, dict) and ref.get('decision_impact_id')
            ), None)
            if impact_id:
                impact_by_finding[str(finding['id'])] = impact_id
        finding_items = [('finding', fid) for fid in impact_by_finding]
        finding_readers = item_readers(conn, org_id, finding_items)
        permitted_impact_ids = [
            impact_by_finding[fid] for kind, fid in finding_items
            if can_see(finding_readers.get((kind, fid), frozenset()), str(user_id))
        ]
        if permitted_impact_ids:
            impacts = conn.execute(
                """SELECT id, decision_id, observation FROM decision_impacts
                   WHERE org_id = %s AND id = ANY(%s::uuid[]) AND currently_observed
                     AND decision_id = ANY(%s::uuid[])""",
                (org_id, permitted_impact_ids, visible_ids),
            ).fetchall()
            for impact in impacts:
                decision_id = str(impact['decision_id'])
                if decision_id not in counts:
                    continue
                counts[decision_id]['current_impact_count'] += 1
                if impact['observation'] == 'divergent':
                    counts[decision_id]['divergent_count'] += 1
                elif impact['observation'] == 'needs_review':
                    counts[decision_id]['review_count'] += 1

    out = []
    for row in rows:
        key = ('decision', str(row['id']))
        if key not in visible_decisions:
            continue
        item = dict(row)
        item['id'] = str(item['id'])
        item['project_id'] = str(item['project_id']) if item.get('project_id') else None
        item['sources'] = source_names.get(item['id'], [])
        item.update(counts.get(item['id'], {
            'current_impact_count': 0, 'divergent_count': 0, 'review_count': 0,
        }))
        out.append(item)
    return out
