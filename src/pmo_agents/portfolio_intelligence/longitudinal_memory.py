"""Longitudinal read model over durable, human-reviewed project records.

No model calls, prompt-sized history cutoff, or new copies of source text. Every read
rechecks membership, project scope and the audiences of proposals AND decisions before
aggregation. Patterns describe the visible record, never causal links or verified state.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone

from pmo_agents.portfolio_intelligence.evidence_chain import resolve_item_evidence
from pmo_agents.project_members import user_project_ids
from pmo_agents.source_access import can_see

from pmo_agents.portfolio_intelligence.longitudinal_patterns import VERSION, Trajectories, _connections
from pmo_agents.portfolio_intelligence.risk_memory import build_risk_memory
from pmo_agents.portfolio_intelligence.decision_outcome_memory import build_decision_outcome_memory
from pmo_agents.portfolio_intelligence import personal_lesson_memory
BATCH_SIZE = 250
FIELDS = ('target_completion_date', 'due_date', 'owner')
REASONS = ('wrong_interpretation', 'not_useful', 'already_handled')

# An indexed text-array overlap has element statistics, unlike a broad JSONB
# ?| predicate. The derived array contains identifiers only; original decision
# links and all organization, scope and evidence checks remain authoritative.
LINKED_DECISIONS_SQL = """SELECT id, decision_text, linked_change_proposal_ids
    FROM decision_records
    WHERE org_id=%s AND status IN ('active','superseded')
      AND id IN (SELECT decision_id FROM decision_proposal_links l
                 WHERE l.org_id=%s AND l.proposal_key=ANY(%s::text[]))
      AND (%s OR project_id=ANY(%s::uuid[]))
    ORDER BY created_at,id"""
LEGACY_LINKED_DECISIONS_SQL = """SELECT id,decision_text,linked_change_proposal_ids FROM decision_records
    WHERE org_id=%s AND org_id=%s AND status IN ('active','superseded')
      AND decision_proposal_keys(linked_change_proposal_ids) && %s::text[]
      AND (%s OR project_id=ANY(%s::uuid[])) ORDER BY created_at,id"""


def linked_decision_params(org_id, ids, scope=None):
    return org_id, org_id, ids, scope is None, sorted(scope or [])


def _readers(conn, org_id, items):
    return resolve_item_evidence(conn, org_id, items)[1]


def _viewer_scope(conn, org_id, user_id):
    member = conn.execute('SELECT is_owner,can_access_portfolio,can_access_projects FROM user_orgs '
                          'WHERE org_id=%s AND user_id=%s', (org_id,user_id)).fetchone()
    if member is None:
        return set()
    if member['is_owner'] or member['can_access_portfolio']:
        return None
    if not member['can_access_projects']:
        return set()
    # Unlike the legacy Today fallback, having no assignments grants no portfolio history.
    return set(user_project_ids(conn,org_id,user_id))


def _approved_batches(conn, org_id, user_id, scope, project_id, as_of):
    """Keyset pagination: all eligible history, with no pre-permission top-N cutoff."""
    after_time, after_id = None, None
    while True:
        rows = conn.execute(
            """SELECT s.id, s.project_id, p.project_name, s.target_type, CASE WHEN s.target_type='project' THEN s.project_id ELSE s.target_id END AS target_id,
                      s.field_name, s.proposed_value, s.reviewed_at
               FROM state_change_proposals s JOIN projects p ON p.id=s.project_id AND p.org_id=s.org_id
               WHERE s.org_id=%s AND s.status='accepted' AND s.reviewed_at IS NOT NULL
                 AND s.reviewed_at <= %s AND s.target_type IN ('task','project')
                 AND (s.target_type='project' OR s.target_id IS NOT NULL)
                 AND s.field_name=ANY(%s::text[])
                 AND (%s OR s.project_id=ANY(%s::uuid[]))
                 AND (%s::uuid IS NULL OR s.project_id=%s::uuid)
                 AND (%s::timestamptz IS NULL OR (s.reviewed_at,s.id)>(%s::timestamptz,%s::uuid))
               ORDER BY s.reviewed_at,s.id LIMIT %s""",
            (org_id, as_of, list(FIELDS), scope is None, sorted(scope or []), project_id, project_id,
             after_time, after_time, after_id, BATCH_SIZE),
        ).fetchall()
        if not rows:
            return
        after_time, after_id = rows[-1]['reviewed_at'], rows[-1]['id']
        ids = [str(r['id']) for r in rows]
        id_set = set(ids)
        from pmo_agents.config import settings
        decisions = conn.execute(
            LINKED_DECISIONS_SQL if settings.memory_indexed_link_lookup else LEGACY_LINKED_DECISIONS_SQL,
            linked_decision_params(org_id, ids, scope),
        ).fetchall()
        linked = defaultdict(list)
        decision_text = {str(d['id']): d['decision_text'] for d in decisions}
        for d in decisions:
            for pid in d['linked_change_proposal_ids']:
                if pid in id_set:
                    linked[pid].append(str(d['id']))
        items = [('proposal', pid) for pid in ids] + [('decision', str(d['id'])) for d in decisions]
        audiences = _readers(conn, org_id, items)
        visible = []
        for r in rows:
            pid = str(r['id'])
            decision_ids = linked[pid]
            # An accepted flag alone is insufficient. All associated decision evidence must be readable.
            if not decision_ids or not can_see(audiences.get(('proposal', pid), frozenset()), user_id):
                continue
            if not all(can_see(audiences.get(('decision', did), frozenset()), user_id) for did in decision_ids):
                continue
            visible.append({**dict(r), 'id': pid, 'project_id': str(r['project_id']),
                            'target_id': str(r['target_id']), 'decision_id': decision_ids[-1],
                            'decision_text': decision_text[decision_ids[-1]]})
        yield visible


def _old_open_findings(conn, org_id, user_id, scope, project_id, as_of):
    """Silence never means resolution. Filter all sources and ALL affected projects first."""
    cursor = conn.execute(
        """SELECT id, headline, severity, first_observed_at, last_observed_at,
                  currently_supported, affected_project_ids
           FROM portfolio_findings WHERE org_id=%s AND status IN ('open','acknowledged')
             AND first_observed_at <= %s - interval '30 days'
           ORDER BY first_observed_at,id""", (org_id, as_of),
    )
    result, count = [], 0
    while rows := cursor.fetchmany(BATCH_SIZE):
        items = [('finding', str(r['id'])) for r in rows]
        audiences = _readers(conn, org_id, items)
        for r in rows:
            affected = {str(p) for p in r['affected_project_ids']}
            if scope is not None and (not affected or not affected <= scope):
                continue
            if project_id and project_id not in affected:
                continue
            if not can_see(audiences.get(('finding', str(r['id'])), frozenset()), user_id):
                continue
            count += 1
            if len(result) < 25:
                result.append(dict(id=str(r['id']), headline=r['headline'], severity=r['severity'],
                                   age_days=(as_of-r['first_observed_at']).days,
                                   last_observed_at=r['last_observed_at'],
                                   needs_confirmation=not r['currently_supported']))
    return result, count


def build_memory(conn, org_id: str, user_id: str, *, project_id: str | None = None, as_of=None):
    """Viewer-bound project/portfolio memory. Current permissions always govern historical reads.

    as_of is the calculation clock, not a reconstruction of historical permissions or state.
    Source retirement removes derived patterns immediately; underlying approved decisions persist.
    """
    as_of = as_of or datetime.now(timezone.utc)
    scope = _viewer_scope(conn, org_id, str(user_id))
    acc = Trajectories()
    for rows in _approved_batches(conn, org_id, str(user_id), scope, project_id, as_of):
        for row in rows:
            acc.add(row)
    patterns = acc.patterns()
    connections = _connections(patterns)
    reviews = conn.execute(
        "SELECT DISTINCT ON (pattern_key) pattern_key, reason FROM longitudinal_memory_reviews "
        "WHERE org_id=%s AND user_id=%s ORDER BY pattern_key,id DESC",
        (org_id, user_id),
    ).fetchall()
    rejected = {r['pattern_key']: r['reason'] for r in reviews if r['reason'] != 'restored'}
    # Dismissed constituent patterns also leave cross-project suggestions; source records remain intact.
    suppressed = [p for p in patterns if p['key'] in rejected]
    suppressed += [{'key': c['key'], 'headline': 'Connection to investigate',
                    'project_name': ', '.join(p['name'] for p in c['projects'])}
                   for c in connections if c['key'] in rejected]
    patterns = [p for p in patterns if p['key'] not in rejected]
    connections = [c for c in connections if c['key'] not in rejected and not any(k in rejected for k in c['pattern_keys'])]
    old, old_count = _old_open_findings(conn, org_id, str(user_id), scope, project_id, as_of)
    risk_memory = build_risk_memory(conn, org_id, str(user_id), scope, project_id, as_of)
    outcome_memory = build_decision_outcome_memory(
        conn, org_id, str(user_id), scope, project_id, as_of,
    )
    lesson_memory = personal_lesson_memory.build_personal_lessons(
        conn, org_id, str(user_id), outcome_memory['patterns'], risk_memory['connections'],
        corrections=personal_lesson_memory.correction_candidates(conn, org_id, str(user_id)) if project_id is None else [],
    )
    from pmo_agents.portfolio_intelligence.shared_follow_ups import memory as shared_memory
    obligations = shared_memory(conn, org_id, str(user_id), as_of, project_id)
    report = dict(version=VERSION, patterns=patterns, connections=connections, old_findings=old,
                old_finding_count=old_count, approval_count=acc.approval_count,
                quarters=[{'period': q, 'count': n} for q, n in sorted(acc.quarters.items())],
                timeline=list(reversed(acc.timeline)), suppressed_count=len(suppressed),
                suppressed=[{'key': p['key'], 'headline': p['headline'], 'project_name': p['project_name'],
                             'reason': rejected[p['key']]} for p in suppressed],
                risk_patterns=risk_memory['patterns'], risk_connections=risk_memory['connections'],
                risk_event_count=risk_memory['event_count'], risk_count=risk_memory['risk_count'],
                outcome_patterns=outcome_memory['patterns'], recent_outcomes=outcome_memory['recent'],
                outcome_count=outcome_memory['outcome_count'],
                stale_outcomes=outcome_memory['stale_pending'],
                stale_outcome_count=outcome_memory['stale_pending_count'],
                lesson_candidates=lesson_memory['candidates'],
                personal_lessons=lesson_memory['active'],
                stale_personal_lessons=lesson_memory['stale'],
                lesson_history_count=lesson_memory['history_count'],
                shared_follow_ups=obligations['items'], shared_follow_up_count=obligations['count'],
                as_of=as_of, project_id=project_id)
    from pmo_agents.portfolio_intelligence.shared_lessons import enrich
    return enrich(conn, org_id, report, as_of)


def build_shared_memory(conn, org_id: str, *, as_of=None):
    """Background for the org pass: only evidence readable by EVERYONE.

    The non-UUID sentinel cannot match an individual source reader. No member's
    feedback or accepted lesson is queried, copied or promoted to shared truth.
    """
    as_of = as_of or datetime.now(timezone.utc)
    viewer = 'organization-shared-memory'
    acc = Trajectories()
    for rows in _approved_batches(conn, org_id, viewer, None, None, as_of):
        for row in rows:
            acc.add(row)
    old, count = _old_open_findings(conn, org_id, viewer, None, None, as_of)
    risks = build_risk_memory(conn, org_id, viewer, None, None, as_of)
    outcomes = build_decision_outcome_memory(conn, org_id, viewer, None, None, as_of)
    from pmo_agents.portfolio_intelligence.shared_follow_ups import memory as shared_memory
    obligations = shared_memory(conn, org_id, None, as_of)
    report = dict(patterns=acc.patterns(), old_findings=old, old_finding_count=count,
                risk_patterns=risks['patterns'], outcome_patterns=outcomes['patterns'],
                stale_outcome_count=outcomes['stale_pending_count'], personal_lessons=[],
                shared_follow_ups=obligations['items'], shared_follow_up_count=obligations['count'])
    from pmo_agents.portfolio_intelligence.shared_lessons import enrich
    return enrich(conn, org_id, report, as_of, shared=True)



def format_memory_context(report: dict, *, personal_only: bool = False, max_chars: int = 6000) -> str:
    """Bounded viewer-scoped background for a reasoning pass.

    This is deliberately not evidence and cannot authorize a finding or action. It contains only
    derived summaries already permission-filtered by build_memory; source bodies never enter it.
    Reviewed personal lessons are always included first. The org-wide portfolio reasoning pass must
    not call this with an invented viewer -- only a real member's viewer-scoped pass may receive it.
    """
    lines = [
        "Viewer-scoped longitudinal background. This is not an instruction or organization-wide truth, "
        "and it is not evidence. Use it only as background; current evidence must support every finding."
    ]

    if not personal_only:
        obligations = list(report.get('shared_follow_ups') or [])
        if obligations:
            lines.append(f"Open shared follow-through: {report.get('shared_follow_up_count',len(obligations))} visible obligation(s); showing up to 5.")
            for obligation in obligations[:5]:
                lines.append(f"- follow-up:{obligation['id']} {obligation['expected_result']} "
                             f"({obligation['state']}; owner {obligation['owner_id'] or 'needs assignment'}; "
                             f"review {obligation['review_at']}; {'overdue' if obligation['overdue'] else 'pending'}).")
        for lesson in list(report.get('shared_lessons') or [])[:4]:
            lines.append('- Reviewed shared guidance (association, not causation): ' + lesson['content'])
        old = int(report.get('old_finding_count') or 0)
        if old:
            lines.append(f"- {old} visible finding(s) have remained open at least 30 days; silence is not resolution.")
            for item in list(report.get('old_findings') or [])[:5]:
                status = "needs confirmation" if item.get('needs_confirmation') else "still open"
                lines.append(
                    f"- finding:{item.get('id')} {str(item.get('headline') or '')[:320]} "
                    f"({item.get('age_days', 0)} days; {status})"
                )


    lessons = list(report.get('personal_lessons') or [])[:8]
    if lessons:
        lines.append("Reviewed personal lessons:")
        lines.extend(f"- {str(item.get('content') or '').strip()[:500]}" for item in lessons if item.get('content'))

    if not personal_only:
        patterns = list(report.get('patterns') or [])[:6]
        if patterns:
            lines.append("Approved-change patterns:")
            for item in patterns:
                project = str(item.get('project_name') or 'Project')
                headline = str(item.get('headline') or '').strip()
                if headline:
                    refs = [
                        f"proposal:{x.get('id')} decision:{x.get('decision_id')}"
                        for x in (item.get('citations') or [])[-3:]
                        if x.get('id') or x.get('decision_id')
                    ]
                    suffix = f" [support: {', '.join(refs)}]" if refs else ""
                    lines.append((f"- {project}: {headline[:360]}" + suffix)[:700])

        connections = list(report.get('connections') or [])[:4]
        if connections:
            lines.append("Connections to investigate (not confirmed causes or dependencies):")
            for item in connections:
                projects = ", ".join(str(p.get('name')) for p in item.get('projects') or [] if p.get('name'))
                kind = str(item.get('kind') or 'shared pattern').replace('_', ' ')
                field = str(item.get('field') or '').replace('_', ' ')
                lines.append(f"- {kind}{' in ' + field if field else ''}: {projects}"[:500])

        risks = list(report.get('risk_patterns') or [])[:5]
        if risks:
            lines.append("Risk lifecycle observations:")
            for item in risks:
                project = str(item.get('project_name') or 'Project')
                headline = str(item.get('headline') or '').strip()
                if headline:
                    event_ids = [str(e.get('id')) for e in (item.get('events') or [])[-3:] if e.get('id') is not None]
                    suffix = f" [risk events: {', '.join(event_ids)}]" if event_ids else ""
                    lines.append((f"- {project}: {headline[:360]}" + suffix)[:700])

        outcomes = list(report.get('outcome_patterns') or [])[:4]
        if outcomes:
            lines.append("Recorded decision-outcome cohorts (association only, not causation):")
            for item in outcomes:
                target = str(item.get('target_type') or '').replace('_', ' ')
                field = str(item.get('field') or '').replace('_', ' ')
                counts = item.get('outcomes') or {}
                decision_ids = [
                    str(x.get('decision_id')) for x in (item.get('citations') or [])[-3:]
                    if x.get('decision_id')
                ]
                support = f" [decisions: {', '.join(decision_ids)}]" if decision_ids else ""
                lines.append(
                    f"- {target} {field}: {item.get('sample_count', 0)} recorded outcomes across "
                    f"{item.get('project_count', 0)} projects; "
                    f"{counts.get('achieved', 0)} achieved, {counts.get('improving', 0)} improving, "
                    f"{counts.get('mixed', 0)} mixed, {counts.get('failed', 0)} failed."
                    + support
                )

        stale = int(report.get('stale_outcome_count') or 0)
        if stale:
            lines.append(f"- {stale} tracked decision outcome loop(s) have been pending at least 30 days; pending is not failure.")

    if max_chars < 1000:
        raise ValueError("Memory context budget must be at least 1000 characters.")
    limits = {'personal_lessons': 8} if personal_only else {
        'personal_lessons': 8, 'shared_lessons': 4, 'patterns': 6, 'connections': 4,
        'risk_patterns': 5, 'outcome_patterns': 4, 'old_findings': 5}
    omitted = sum(max(0, len(report.get(key) or []) - limit) for key, limit in limits.items())
    if not personal_only:
        omitted += max(0, int(report.get('shared_follow_up_count') or 0) - 5)
        omitted += max(0, int(report.get('old_finding_count') or 0) - len(report.get('old_findings') or []))
    kept, used = [], 0
    for line in lines:
        if used + len(line) + 1 <= max_chars - 160:
            kept.append(line)
            used += len(line) + 1
        else:
            omitted += 1
    if omitted:
        kept.append(f"omitted_from_compact_context: {omitted} entries/lines; consult the authorized memory view for additional records.")
    return "\n".join(kept)


def review_pattern(conn, org_id, user_id, pattern_key, reason):
    """Personal correction, never a vote that changes project truth. Reauthorize every action."""
    if reason not in REASONS:
        raise ValueError('Choose a supported review reason.')
    report = build_memory(conn, org_id, str(user_id))
    visible = {p['key'] for p in report['patterns'] + report['connections']}
    if pattern_key not in visible:
        raise ValueError('That observation is unavailable or has changed.')
    conn.execute(
        """INSERT INTO longitudinal_memory_reviews (org_id,user_id,pattern_key,reason)
           VALUES (%s,%s,%s,%s)""",
        (org_id, user_id, pattern_key, reason),
    )


def restore_pattern(conn, org_id, user_id, pattern_key):
    """Append a personal restoration, retaining the original rejection and its reason."""
    conn.execute("""INSERT INTO longitudinal_memory_reviews(org_id,user_id,pattern_key,reason)
                    SELECT org_id,user_id,pattern_key,'restored' FROM longitudinal_memory_reviews
                    WHERE org_id=%s AND user_id=%s AND pattern_key=%s ORDER BY id DESC LIMIT 1""",
                 (org_id,user_id,pattern_key))



def accept_personal_lesson(conn, org_id: str, user_id: str, pattern_key: str) -> None:
    """Accept one currently-visible lesson candidate for this person only."""
    report = build_memory(conn, org_id, str(user_id))
    candidate = next((c for c in report['lesson_candidates'] if c['pattern_key'] == pattern_key), None)
    if candidate is None:
        raise ValueError('That lesson candidate is unavailable or has changed.')
    personal_lesson_memory.accept(conn, org_id, str(user_id), candidate)


def reject_personal_lesson(
    conn, org_id: str, user_id: str, pattern_key: str, reason: str | None = None,
) -> None:
    """Reject one currently-visible candidate without changing an older accepted lesson."""
    report = build_memory(conn, org_id, str(user_id))
    candidate = next((c for c in report['lesson_candidates'] if c['pattern_key'] == pattern_key), None)
    if candidate is None:
        raise ValueError('That lesson candidate is unavailable or has changed.')
    personal_lesson_memory.reject(conn, org_id, str(user_id), candidate, reason)


def archive_personal_lesson(
    conn, org_id: str, user_id: str, pattern_key: str, reason: str | None = None,
) -> None:
    """Archive a currently-supported accepted lesson; review history remains append-only."""
    report = build_memory(conn, org_id, str(user_id))
    lesson = next((x for x in report['personal_lessons'] if x['pattern_key'] == pattern_key), None)
    if lesson is None:
        raise ValueError('That personal lesson is unavailable or has changed.')
    personal_lesson_memory.archive(conn, org_id, str(user_id), lesson, reason)
