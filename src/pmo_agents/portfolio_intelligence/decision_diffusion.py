"""Track where an applied decision needs follow-through; never send or rewrite downstream work.

An observed matching value is evidence about one artifact, not proof that a team has adopted a
whole decision. A confirmed relationship establishes a place to review, not a stale assumption.
"""
from __future__ import annotations

import json
import uuid
from collections import defaultdict

from pmo_agents.portfolio_intelligence import follow_through_reading as reading
from pmo_agents.portfolio_intelligence.claims import source_refs

_MAX_CONNECTIONS = 5


def _union(left, right):
    return left + [value for value in right if value not in left]


_SOURCE_PHRASES = {
    "outlook_email": "an Outlook email", "gmail": "a Gmail email", "email": "an email",
    "meeting_transcript": "a meeting transcript", "slack": "a Slack message", "teams": "a Teams message",
    "jira": "Jira", "smartsheet": "Smartsheet", "manual": "an update added by hand",
}


def _source_phrase(source_kind) -> str:
    """Name a claim's source in a headline: 'outlook_email' -> 'an Outlook email'."""
    kind = str(source_kind or "")
    return _SOURCE_PHRASES.get(kind) or (kind.replace("_", " ") if kind else "a source")


def _path_step(relationship):
    return {key: str(relationship[key]) for key in (
        'source_project_id', 'target_project_id', 'source_project_name', 'target_project_name',
        'relationship_type')} | {'relationship_id': str(relationship['id'])}


def _direct_dependency_commitment_gap(conn, org_id: str, place: dict, change: dict) -> dict | None:
    """Strengthen a direct dependency review when the approved task is the exact upstream task.

    A project-level dependency alone is too coarse to compare dates. This only reasons when the
    confirmed relationship evidence names the changed task as the prerequisite, and only against
    explicit source-backed downstream customer commitments.
    """
    if place.get('depth') != 1 or change.get('target_type') != 'task' or change.get('field') != 'due_date':
        return None
    path = place.get('path') or []
    if not path or path[0].get('relationship_type') != 'dependency':
        return None
    upstream_task = str(change.get('target_id') or '')
    dependency_refs = [
        ref for ref in (place.get('evidence_refs') or [])
        if isinstance(ref, dict) and ref.get('kind') == 'task_dependency'
        and str(ref.get('source_task_id') or '') == upstream_task
    ]
    if not dependency_refs:
        return None
    expected = str(change.get('value') or '')
    if not expected:
        return None
    claims = conn.execute(
        "SELECT id, normalized_value, source_kind, evidence_refs FROM evidence_claims "
        "WHERE org_id = %s AND project_id = %s AND subject_type = 'project' AND subject_id = %s "
        "AND predicate = 'committed_delivery_date' AND active ORDER BY normalized_value, first_observed_at, id",
        (org_id, place['target_project_id'], place['target_project_id']),
    ).fetchall()
    conflicts = [c for c in claims if str(c['normalized_value']) < expected]
    if not conflicts:
        return None
    earliest = conflicts[0]
    refs = []
    for claim in conflicts:
        refs = _union(refs, list(claim['evidence_refs'] or []) + [
            {'kind': 'evidence_claim', 'claim_id': str(claim['id'])}
        ])
    return {
        'kind': reading.CUSTOMER_COMMITMENT,
        'observation': 'divergent',
        'severity': 'high',
        'observed_value': earliest['normalized_value'],
        'evidence_refs': refs,
    }


def _direct_dependency_task_gap(conn, org_id: str, place: dict, change: dict) -> dict | None:
    """Detect a concrete sequencing break on the exact dependent task.

    This does not reason from a project-level relationship alone. The confirmed relationship must
    name the changed task as the prerequisite and the downstream task as the dependent work item.
    """
    if place.get('depth') != 1 or change.get('target_type') != 'task' or change.get('field') != 'due_date':
        return None
    path = place.get('path') or []
    if not path or path[0].get('relationship_type') != 'dependency':
        return None
    upstream_task = str(change.get('target_id') or '')
    dependency_refs = [
        ref for ref in (place.get('evidence_refs') or [])
        if isinstance(ref, dict) and ref.get('kind') == 'task_dependency'
        and str(ref.get('source_task_id') or '') == upstream_task
        and ref.get('target_task_id')
    ]
    if not dependency_refs:
        return None
    expected = str(change.get('value') or '')
    if not expected:
        return None
    target_ids = sorted({str(ref['target_task_id']) for ref in dependency_refs})
    rows = conn.execute(
        """SELECT t.id, t.title, t.due_date
           FROM tasks t JOIN projects p ON p.id = t.project_id
           WHERE p.org_id = %s AND t.id = ANY(%s::uuid[])
             AND t.due_date IS NOT NULL AND t.status NOT IN ('done', 'cancelled')
           ORDER BY t.due_date, t.id""",
        (org_id, target_ids),
    ).fetchall()
    conflicts = [row for row in rows if str(row['due_date']) < expected]
    if not conflicts:
        return None

    conflict_ids = [str(row['id']) for row in conflicts]
    source_rows = conn.execute(
        """SELECT ts.task_id, ts.source, ts.label,
                  COALESCE(ts.source_message_id, ts.inbox_message_id) AS message_id, ts.url
           FROM task_sources ts
           JOIN tasks t ON t.id = ts.task_id
           JOIN projects p ON p.id = t.project_id
           WHERE p.org_id = %s AND ts.task_id = ANY(%s::uuid[])
             AND ts.fields ? 'due_date'
           ORDER BY ts.task_id, ts.first_seen_at, ts.id""",
        (org_id, conflict_ids),
    ).fetchall()

    # A surviving personal-source label without its immutable message id cannot be authorized.
    # Do not turn it into a public sequencing conclusion; generic relationship review remains.
    for source in source_rows:
        kind = str(source['source'] or '').casefold()
        if source['message_id'] is None and (
            'email' in kind or 'calendar' in kind or kind in ('gmail', 'meeting_transcript', 'teams_transcript')
        ):
            return None

    refs = [{
        'kind': 'task_schedule',
        'task_id': str(row['id']),
        'due_date': str(row['due_date']),
        'excerpt': f"{row['title'] or 'Dependent task'} is due {row['due_date']}.",
    } for row in conflicts]
    for source in source_rows:
        ref = {
            'kind': 'task_source',
            'task_id': str(source['task_id']),
            'source': source['source'],
            'excerpt': source['label'],
        }
        if source['message_id']:
            ref['message_id'] = str(source['message_id'])
        if source['url']:
            ref['url'] = source['url']
        refs = _union(refs, [ref])

    earliest = conflicts[0]
    return {
        'kind': reading.DEPENDENT_TASK,
        'observation': 'divergent',
        'severity': 'high',
        'observed_value': str(earliest['due_date']),
        'dependent_task': str(earliest['title'] or earliest['id']),
        'evidence_refs': refs,
    }


def _relationship_places(relationships, source_project_id):
    """One place per starting confirmed connection and reachable project, at most five edges.

    Breadth-first layers merge evidence from equally short paths before extending the next layer.
    We do not enumerate all walks, revisit the origin, or pass through a cycle. Identity uses the
    starting relationship and target, so changing intermediate connections preserves human review.
    The displayed path is one deterministic shortest path; permissions intersect all retained refs.
    """
    outgoing = defaultdict(list)
    for relationship in sorted(relationships, key=lambda r: str(r['id'])):
        outgoing[str(relationship['source_project_id'])].append(relationship)
    places = []
    for anchor in outgoing[source_project_id]:
        target = str(anchor['target_project_id'])
        if target == source_project_id:
            continue
        initial = dict(target_project_id=target, label=anchor['target_project_name'], depth=1,
            project_ids=[source_project_id, target], path=[_path_step(anchor)],
            evidence_refs=list(anchor['evidence_refs'] or []) +
                [{'kind': 'project_relationship', 'relationship_id': str(anchor['id'])}])
        reached = {target: initial}
        frontier = [target]
        for depth in range(2, _MAX_CONNECTIONS + 1):
            next_frontier = []
            for parent in frontier:
                before = reached[parent]
                for relationship in outgoing[parent]:
                    child = str(relationship['target_project_id'])
                    if child == source_project_id or (child in reached and reached[child]['depth'] < depth):
                        continue
                    refs = _union(before['evidence_refs'], list(relationship['evidence_refs'] or []) +
                                  [{'kind': 'project_relationship', 'relationship_id': str(relationship['id'])}])
                    projects = _union(before['project_ids'], [child])
                    if child in reached:
                        reached[child]['evidence_refs'] = _union(reached[child]['evidence_refs'], refs)
                        reached[child]['project_ids'] = _union(reached[child]['project_ids'], projects)
                    else:
                        reached[child] = dict(target_project_id=child, label=relationship['target_project_name'],
                            depth=depth, project_ids=projects, path=before['path'] + [_path_step(relationship)],
                            evidence_refs=refs)
                        next_frontier.append(child)
            frontier = next_frontier
            if not frontier:
                break
        for project_id, place in reached.items():
            # Keep the original direct relationship artifact key and every prior review ID.
            key = f"relationship:{anchor['id']}"
            if place['depth'] > 1:
                key += f':project:{project_id}'
            places.append(dict(**place, artifact_key=key))
    return places


def record_applied_change(conn, proposal: dict, actor: str, reason: str | None) -> str:
    refs = source_refs(proposal['evidence_refs'], proposal['inbox_message_id'])
    target_type = proposal['target_type']
    target_id = str(proposal['target_id'] or proposal['project_id'])
    change = dict(target_type=target_type, target_id=target_id, field=proposal['field_name'],
                  previous_value=proposal['current_value'], value=proposal['proposed_value'])
    return _record_change(conn, org_id=str(proposal['org_id']), project_id=str(proposal['project_id']),
        change=change, actor=actor, rationale=reason or proposal['rationale'], evidence_refs=refs,
        decision_key=f"applied:{proposal['id']}", linked_proposals=[str(proposal['id'])],
        impact_time=proposal['impact_time'], impact_budget=proposal['impact_budget'], impact_scope=proposal['impact_scope'])


def record_approved_task_update(conn, org_id: str, update: dict, actor: str) -> str:
    """The older bounded task-update review path records its actual executed human decision too.

    Its log is the observed change record, not an invented source quote or state-change proposal.
    Auto-applied suggestions never call this helper.
    """
    change = dict(target_type='task', target_id=str(update['task_id']), field=update['field'],
                  previous_value=update['previous_value'], value=update['new_value'])
    return _record_change(conn, org_id=org_id, project_id=str(update['project_id']), change=change,
        actor=actor, rationale=update['rationale'], decision_key=f"task-update:{update['id']}",
        evidence_refs=[{'kind': 'task_update', 'task_update_log_id': str(update['id']),
                        'project_id': str(update['project_id']), 'field': update['field']}])


def _record_change(conn, *, org_id, project_id, change, actor, rationale, evidence_refs,
                   decision_key, linked_proposals=None, impact_time=None, impact_budget=None, impact_scope=None):
    from pmo_agents.decisions import create_decision
    previous = conn.execute("SELECT id FROM decision_records WHERE org_id = %s AND status = 'active' "
                            "AND project_id = %s AND applied_change->>'target_type' = %s "
                            "AND applied_change->>'target_id' = %s AND applied_change->>'field' = %s "
                            'ORDER BY created_at DESC, id LIMIT 1',
                            (org_id, project_id, change['target_type'], change['target_id'], change['field'])).fetchone()
    decision_id = create_decision(
        conn, org_id=org_id, project_id=project_id, actor=actor,
        decision_key=decision_key,
        decision_text=f"Approved {change['target_type']} {change['field'].replace('_', ' ')} change",
        rationale=rationale, evidence_refs=evidence_refs,
        linked_change_proposal_ids=linked_proposals, impact_time=impact_time,
        impact_budget=impact_budget, impact_scope=impact_scope,
        supersedes_id=str(previous['id']) if previous else None,
    )
    conn.execute('UPDATE decision_records SET applied_change = %s::jsonb WHERE id = %s', (json.dumps(change), decision_id))
    return decision_id


def observe_impacts(conn, org_id: str) -> list[dict]:
    from pmo_agents.portfolio_intelligence.cross_project import fetch_active_relationships
    relationships = fetch_active_relationships(conn, org_id)
    decisions = conn.execute(
        "SELECT d.*, p.project_name FROM decision_records d JOIN projects p ON p.id = d.project_id AND p.org_id = d.org_id "
        "WHERE d.org_id = %s AND d.status = 'active' AND d.applied_change <> '{}'::jsonb", (org_id,),
    ).fetchall()
    out = []
    places_by_project = {}
    for decision in decisions:
        change = decision['applied_change']
        refs = source_refs(decision['evidence_refs'])
        base = dict(decision_id=str(decision['id']), source_project_id=str(decision['project_id']),
                    expected_value=change['value'], decision_text=decision['decision_text'], field=change['field'])
        if change['target_type'] == 'task':
            sources = conn.execute(
                'SELECT ts.* FROM task_sources ts JOIN tasks t ON t.id = ts.task_id JOIN projects p ON p.id = t.project_id '
                'WHERE ts.task_id = %s AND p.id = %s AND p.org_id = %s AND ts.external_id IS NOT NULL '
                'AND ts.fields ? %s', (change['target_id'], decision['project_id'], org_id, change['field']),
            ).fetchall()
            behind = _sources_behind(conn, org_id, sources)
            for source in sources:
                values = source['observed_values']
                observed = values.get(change['field'])
                state = ('matches' if observed == change['value'] else 'divergent') if change['field'] in values else 'unknown'
                stale = behind.get(str(source['external_source']))
                said = reading.read(reading.Fact(
                    kind=reading.SOURCE, observation=state, label=source['label'], field=change['field'],
                    expected=change['value'], observed=observed,
                    source_name=stale['name'] if stale else _tool_name(source['source']),
                    last_read=(stale['last_read'] or source.get('observed_at')) if stale else None, stale=bool(stale)))
                source_ref = dict(source=source['source'], task_source_id=str(source['id']), url=source['url'],
                                  excerpt=f"{source['label']}: {change['field']} = {observed if state != 'unknown' else 'not observed'}")
                if source['source_message_id'] or source['inbox_message_id']:
                    source_ref['message_id'] = str(source['source_message_id'] or source['inbox_message_id'])
                out.append(dict(**base, target_project_id=str(decision['project_id']), artifact_key=f"source:{source['id']}",
                                jira_ticket=source['external_id'] if source['source'] in ('jira','jira_cloud_ppm')
                                    and change['field'] == 'due_date' else None,
                                jira_fresh=not stale, jira_connector=source['external_source'], jira_observed_at=source['observed_at'],
                                label=source['label'], observation=state, reading=said, observed_value=observed,
                                evidence_refs=refs + [source_ref]))
        elif change['target_type'] == 'project' and change['field'] == 'target_completion_date':
            claims = conn.execute(
                "SELECT id, normalized_value, source_kind, evidence_refs FROM evidence_claims "
                "WHERE org_id = %s AND project_id = %s AND subject_type = 'project' "
                "AND subject_id = %s AND predicate = 'target_completion_date' AND active "
                "ORDER BY first_observed_at, id",
                (org_id, decision['project_id'], decision['project_id']),
            ).fetchall()
            for claim in claims:
                observed = claim['normalized_value']
                state = 'matches' if observed == change['value'] else 'divergent'
                label = f"the {decision['project_name']} date in {_source_phrase(claim['source_kind'])}"
                said = reading.read(reading.Fact(
                    kind=reading.CLAIM, observation=state, label=label, field=change['field'], expected=change['value'],
                    observed=observed, source_name=_source_phrase(claim['source_kind'])))
                claim_refs = list(claim['evidence_refs'] or []) + [
                    {'kind': 'evidence_claim', 'claim_id': str(claim['id'])}
                ]
                out.append(dict(
                    **base, target_project_id=str(decision['project_id']),
                    artifact_key=f"claim:{claim['id']}",
                    label=label, observation=state, reading=said, observed_value=observed,
                    evidence_refs=_union(refs, claim_refs),
                ))
        origin = str(decision['project_id'])
        if origin not in places_by_project:
            places_by_project[origin] = _relationship_places(relationships, origin)
        for place in places_by_project[origin]:
            names = [place['path'][0]['source_project_name']] + [step['target_project_name'] for step in place['path']]
            fact = reading.Fact(kind=reading.CONNECTED_PLAN, observation='needs_review', label=place['label'],
                                field=change['field'], expected=change['value'], origin=decision['project_name'],
                                path=tuple(names))
            observed_value, severity = None, 'medium'
            place_refs = _union(refs, place['evidence_refs'])
            concrete_gap = _direct_dependency_commitment_gap(conn, org_id, place, change)
            if concrete_gap is None:
                concrete_gap = _direct_dependency_task_gap(conn, org_id, place, change)
            if concrete_gap:
                observed_value = concrete_gap['observed_value']
                severity = concrete_gap.get('severity', severity)
                fact = reading.Fact(kind=concrete_gap['kind'], observation=concrete_gap['observation'], label=place['label'],
                                    field=change['field'], expected=change['value'], observed=observed_value,
                                    dependent_task=concrete_gap.get('dependent_task'))
                place_refs = _union(place_refs, concrete_gap['evidence_refs'])
            out.append(dict(**base, target_project_id=place['target_project_id'], artifact_key=place['artifact_key'],
                            label=place['label'], observation=fact.observation, observed_value=observed_value,
                            severity=severity, reading=reading.read(fact), propagation_path=place['path'],
                            affected_project_ids=place['project_ids'], evidence_refs=place_refs))
    return out


def _sources_behind(conn, org_id: str, sources) -> dict[str, dict]:
    """Connector id -> {name, last_read} for the connected tools behind these task sources whose latest checks are not
    working (failing, signed out, paused, stale, off). A reading from such a tool may no longer be what the tool says."""
    from pmo_agents import source_freshness
    from pmo_agents.schedule.sources import source_name
    ids = set()
    for source in sources:
        try:
            ids.add(str(uuid.UUID(str(source['external_source']))))
        except (ValueError, TypeError):
            continue
    if not ids:
        return {}
    connectors = conn.execute('SELECT id, connector_type FROM org_connectors WHERE org_id = %s AND id = ANY(%s::uuid[])',
                              (org_id, list(ids))).fetchall()
    if not connectors:
        return {}
    fresh = source_freshness.for_org(conn, org_id, [str(c['id']) for c in connectors])
    return {str(c['id']): {'name': source_name(c['connector_type']), 'last_read': fresh[str(c['id'])]['last_success_at']}
            for c in connectors if fresh[str(c['id'])]['state'] in source_freshness.MAY_BE_INCOMPLETE}


def _tool_name(source: str) -> str:
    from pmo_agents.schedule.sources import source_name
    return source_name(source)


def refresh_decision_impacts(conn, org_id: str) -> int:
    """Stable per-place review items. Silence, matching data, or acknowledgement is not resolution."""
    with conn.transaction():
        conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', ('portfolio-findings:' + org_id,))
        impacts = observe_impacts(conn, org_id)
        conn.execute('UPDATE decision_impacts SET currently_observed = false WHERE org_id = %s', (org_id,))
        conn.execute("UPDATE portfolio_findings SET currently_supported = false WHERE org_id = %s "
                     "AND finding_type = 'outcome_follow_up' AND EXISTS "
                     "(SELECT 1 FROM jsonb_array_elements(evidence_refs) r WHERE r ? 'decision_impact_id')", (org_id,))
        for impact in impacts:
            row = conn.execute(
                """INSERT INTO decision_impacts (org_id, decision_id, target_project_id, artifact_key, label,
                     observation, explanation, expected_value, observed_value, evidence_refs, propagation_path)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb)
                   ON CONFLICT (org_id, decision_id, artifact_key) DO UPDATE SET observation = EXCLUDED.observation,
                     explanation = EXCLUDED.explanation, observed_value = EXCLUDED.observed_value,
                     propagation_path = EXCLUDED.propagation_path,
                     evidence_refs = (SELECT jsonb_agg(DISTINCT r) FROM jsonb_array_elements(
                         decision_impacts.evidence_refs || EXCLUDED.evidence_refs) r),
                     currently_observed = true, last_observed_at = now() RETURNING id, evidence_refs""",
                (org_id, impact['decision_id'], impact['target_project_id'], impact['artifact_key'], impact['label'],
                 impact['observation'], impact['reading'].reason, json.dumps(impact['expected_value']),
                 json.dumps(impact['observed_value']), json.dumps(impact['evidence_refs']),
                 json.dumps(impact.get('propagation_path', []))),
            ).fetchone()
            ref = {'decision_impact_id': str(row['id'])}
            existing = conn.execute("SELECT id FROM portfolio_findings WHERE org_id = %s AND evidence_refs @> %s::jsonb",
                                    (org_id, json.dumps([ref]))).fetchone()
            headline, explanation, suggested_action = impact['reading'].headline, impact['reading'].reason, impact['reading'].next_step
            # Keep immutable originals as well as current source refs: later deletion cannot broaden access.
            refs = [ref] + row['evidence_refs'] + [r for r in impact['evidence_refs'] if r not in row['evidence_refs']]
            projects = impact.get('affected_project_ids') or list(dict.fromkeys(
                [impact['source_project_id'], impact['target_project_id']]))
            severity = impact.get('severity', 'medium')
            if existing:
                conn.execute('UPDATE portfolio_findings SET severity = %s, headline = %s, explanation = %s, suggested_action = %s, evidence_refs = %s::jsonb, '
                             'affected_project_ids = %s::jsonb, last_observed_at = now(), '
                             'currently_supported = true WHERE id = %s AND org_id = %s',
                             (severity, headline, explanation, suggested_action, json.dumps(refs), json.dumps(projects), existing['id'], org_id))
            else:
                conn.execute("INSERT INTO portfolio_findings (org_id, finding_type, severity, headline, explanation, "
                             "affected_project_ids, evidence_refs, suggested_action) "
                             "VALUES (%s, 'outcome_follow_up', %s, %s, %s, %s::jsonb, %s::jsonb, %s)",
                             (org_id, severity, headline, explanation, json.dumps(projects), json.dumps(refs),
                              suggested_action))
            if impact.get("jira_ticket") and impact["observed_value"] and impact["expected_value"]:
                from pmo_agents.jira_date_checks import refresh_finding
                refresh_finding(conn, org_id, row["id"], impact)
        return len(impacts)


def review_impact(conn, org_id: str, impact_id: str, status: str, actor: str, reason: str) -> None:
    from pmo_agents.decisions import create_decision
    if status not in ('resolved', 'dismissed', 'open'):
        return
    if status == 'resolved' and not reason.strip():
        raise ValueError('Describe the follow-through and supporting evidence before resolving this item.')
    row = conn.execute('SELECT * FROM decision_impacts WHERE id = %s AND org_id = %s', (impact_id, org_id)).fetchone()
    if row is None:
        raise ValueError('decision impact not found')
    create_decision(conn, org_id=org_id, project_id=str(row['target_project_id']), actor=actor, rationale=reason,
                    decision_text=f'Decision follow-through {status}: {row["label"]}',
                    evidence_refs=row['evidence_refs'] + [{'decision_impact_id': impact_id, 'decision_id': str(row['decision_id'])}])
