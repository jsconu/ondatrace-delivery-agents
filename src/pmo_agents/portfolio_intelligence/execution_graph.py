"""Source-first, reviewable relationships (ADR-0004/0005).

A stable evidence identity gets one immutable proposal and one inference record. Re-observation
only advances last_observed_at; it never overwrites a review or promotes confidence to authority.
The first slice reads structured task dependencies and active named allocations, not free text.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from hashlib import sha256
from itertools import combinations
import json

from pmo_agents.decisions import create_decision
from pmo_agents.state_change_proposals import create_state_change_proposal

TARGET_TYPE = "execution_relationship"


def _key(*parts) -> str:
    return sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def _name(value: str) -> str:
    return " ".join((value or "").split()).casefold()


def infer_relationships(
    dependencies: list[dict], allocations: list[dict], commitments: list[dict] | None = None, *, today: date,
) -> list[dict]:
    """Pure inference. Rows must carry org/project IDs; reject cross-org and same-project pairs.

    A dependency flows from the prerequisite's project to the dependent's project. Shared resource
    identity is only a normalized exact name match, with deliberately lower, heuristic confidence.
    Shared commitments require the same normalized committed-delivery date from the same source
    message in two projects; matching dates alone are never enough. Active allocations mean positive
    hours and a date interval containing today (inclusive, NULL end ongoing).
    """
    out = {}
    dependency_groups = defaultdict(list)
    for d in dependencies:
        if d['source_org_id'] != d['target_org_id'] or d['source_project_id'] == d['target_project_id']:
            continue
        if d.get('source_status') in ('done', 'cancelled') or d.get('target_status') in ('done', 'cancelled'):
            continue
        dependency_groups[(str(d['source_project_id']), str(d['target_project_id']))].append(d)
    for (source_project_id, target_project_id), rows in sorted(dependency_groups.items()):
        rows = sorted(rows, key=lambda d: (str(d['id']), str(d['source_task_id']), str(d['target_task_id'])))
        refs = []
        descriptions = []
        evidence_ids = []
        for d in rows:
            description = (f"{d['target_project_name']}: {d['target_title'] or 'Untitled task'} depends on "
                           f"{d['source_project_name']}: {d['source_title'] or 'Untitled task'}.")
            evidence_id = (str(d['id']), str(d['source_task_id']), str(d['target_task_id']))
            if evidence_id in evidence_ids:
                continue
            evidence_ids.append(evidence_id)
            descriptions.append(description)
            refs.append(dict(source='schedule', kind='task_dependency', dependency_id=str(d['id']),
                             source_task_id=str(d['source_task_id']), target_task_id=str(d['target_task_id']),
                             source_project_id=source_project_id, target_project_id=target_project_id,
                             excerpt=description))
        if not refs:
            continue
        key = _key('dependency', source_project_id, target_project_id, evidence_ids)
        summary = descriptions[0] if len(descriptions) == 1 else (
            f"{rows[0]['source_project_name']} and {rows[0]['target_project_name']} have "
            f"{len(descriptions)} active cross-project task dependencies."
        )
        out[key] = dict(
            inference_key=key, source_project_id=source_project_id,
            target_project_id=target_project_id, relationship_type='dependency',
            description=summary, confidence=0.90,
            assumptions=['Task dependencies may imply a project-level delivery dependency; confirm their significance.'],
            evidence_refs=refs,
        )
    groups = defaultdict(list)
    for a in allocations:
        start, end = a['start_date'], a.get('end_date')
        if isinstance(start, str):
            start = date.fromisoformat(start)
        if isinstance(end, str):
            end = date.fromisoformat(end)
        name = _name(a['person_name'])
        email = (a.get('person_email') or '').strip().casefold()
        identity_kind, identity_value = ('email', email) if email else ('name', name)
        if identity_value and a['hours_per_week'] > 0 and start <= today and (end is None or today <= end):
            groups[(str(a['org_id']), identity_kind, identity_value)].append(a)
    for (_, identity_kind, identity_value), rows in sorted(groups.items()):
        by_project = defaultdict(list)
        for row in rows:
            by_project[str(row['project_id'])].append(row)
        for source_project_id, target_project_id in combinations(sorted(by_project), 2):
            pair_rows = sorted(
                by_project[source_project_id] + by_project[target_project_id],
                key=lambda r: (str(r['project_id']), str(r['id'])),
            )
            allocation_ids = [str(r['id']) for r in pair_rows]
            first = pair_rows[0]
            second = next(
                r for r in pair_rows if str(r['project_id']) != str(first['project_id'])
            )
            # Include stable identity and every active allocation id so changed evidence requires fresh review.
            key = _key('shared_resource', source_project_id, target_project_id,
                       identity_kind, identity_value, allocation_ids)
            if identity_kind == 'email':
                description = (
                    f"{first['project_name']} and {second['project_name']} have active allocations for "
                    f"{first['person_name'].strip()!r} using the same email {identity_value!r}. "
                    "Confirm this shared person should connect the projects."
                )
                confidence = 0.85
                assumptions = [
                    'A matching email is a stronger identity signal but still does not establish project dependency.',
                    'Shared allocations alone do not establish overload or a scheduling conflict.',
                ]
            else:
                description = (f"{first['project_name']} and {second['project_name']} have active allocations for "
                               f"the name {first['person_name'].strip()!r}. Confirm these refer to the same person.")
                confidence = 0.60
                assumptions = [
                    'Matching names may belong to different people.',
                    'Shared allocations alone do not establish overload or a scheduling conflict.',
                ]
            refs = [dict(source='resource_allocations', kind='resource_allocation', allocation_id=str(r['id']),
                         project_id=str(r['project_id']), person_name=r['person_name'],
                         person_email=r.get('person_email'),
                         hours_per_week=float(r['hours_per_week']), start_date=str(r['start_date']),
                         end_date=str(r['end_date']) if r.get('end_date') else None,
                         excerpt=f"{r['project_name']}: {r['person_name']}"
                                 f"{' <' + r['person_email'] + '>' if r.get('person_email') else ''}, "
                                 f"{r['hours_per_week']} hours/week, {r['start_date']} to "
                                 f"{r.get('end_date') or 'ongoing'}.") for r in pair_rows]
            out[key] = dict(
                inference_key=key, source_project_id=source_project_id, target_project_id=target_project_id,
                relationship_type='shared_resource', description=description, confidence=confidence,
                assumptions=assumptions, evidence_refs=refs,
            )

    commitment_groups = defaultdict(list)
    for claim in commitments or []:
        refs = claim.get('evidence_refs') or []
        message_ids = sorted({
            str(ref['message_id']) for ref in refs
            if isinstance(ref, dict) and ref.get('message_id')
        })
        if not message_ids or not claim.get('normalized_value'):
            continue
        for message_id in message_ids:
            commitment_groups[(message_id, str(claim['normalized_value']))].append(claim)
    for (message_id, normalized_date), rows in sorted(commitment_groups.items()):
        by_project = {}
        for row in rows:
            by_project.setdefault(str(row['project_id']), row)
        for a, b in combinations(sorted(by_project.values(), key=lambda r: str(r['project_id'])), 2):
            source_id, target_id = sorted((str(a['project_id']), str(b['project_id'])))
            first = a if str(a['project_id']) == source_id else b
            second = b if first is a else a
            identity = _key('shared_commitment', source_id, target_id, message_id, normalized_date)
            description = (
                f"{first['project_name']} and {second['project_name']} both carry a "
                f"{normalized_date} delivery commitment from the same source. Confirm that the "
                "commitment is genuinely shared before linking the projects."
            )
            out[identity] = dict(
                inference_key=identity,
                source_project_id=source_id,
                target_project_id=target_id,
                relationship_type='shared_commitment',
                description=description,
                confidence=0.75,
                assumptions=[
                    'One source can mention separate commitments; a shared message and date do not prove one shared obligation.',
                    'Confirm the projects should influence each other before enabling propagation.',
                ],
                evidence_refs=[
                    {
                        'source': first.get('source_kind') or 'source_signal',
                        'kind': 'semantic_claim',
                        'claim_id': str(first['id']),
                        'project_id': source_id,
                        'message_id': message_id,
                        'predicate': 'committed_delivery_date',
                        'value': normalized_date,
                        'excerpt': description,
                    },
                    {
                        'source': second.get('source_kind') or 'source_signal',
                        'kind': 'semantic_claim',
                        'claim_id': str(second['id']),
                        'project_id': target_id,
                        'message_id': message_id,
                        'predicate': 'committed_delivery_date',
                        'value': normalized_date,
                        'excerpt': description,
                    },
                ],
            )
    return [out[k] for k in sorted(out)]


def observe_relationships(conn, org_id: str) -> list[dict]:
    """Read only. Both endpoints are scoped before any data can enter an inference."""
    dependencies = conn.execute(
        """SELECT d.id, s.id AS source_task_id, t.id AS target_task_id,
                  s.project_id AS source_project_id, t.project_id AS target_project_id,
                  sp.org_id AS source_org_id, tp.org_id AS target_org_id,
                  sp.project_name AS source_project_name, tp.project_name AS target_project_name,
                  s.title AS source_title, t.title AS target_title,
                  s.status AS source_status, t.status AS target_status
           FROM task_dependencies d JOIN tasks s ON s.id = d.depends_on_task_id
           JOIN tasks t ON t.id = d.task_id
           JOIN projects sp ON sp.id = s.project_id JOIN projects tp ON tp.id = t.project_id
           WHERE sp.org_id = %s AND tp.org_id = %s AND sp.id <> tp.id
             AND sp.status = 'finalized' AND tp.status = 'finalized'""", (org_id, org_id),
    ).fetchall()
    allocations = conn.execute(
        """SELECT a.*, p.org_id, p.project_name FROM resource_allocations a
           JOIN projects p ON p.id = a.project_id WHERE p.org_id = %s AND p.status = 'finalized'
           AND a.start_date <= CURRENT_DATE AND (a.end_date IS NULL OR a.end_date >= CURRENT_DATE)""",
        (org_id,),
    ).fetchall()
    commitments = conn.execute(
        """SELECT c.id, c.project_id, c.normalized_value, c.source_kind, c.evidence_refs,
                  p.project_name
           FROM evidence_claims c JOIN projects p ON p.id = c.project_id AND p.org_id = c.org_id
           WHERE c.org_id = %s AND c.active AND c.subject_type = 'project'
             AND c.predicate = 'committed_delivery_date' AND p.status = 'finalized'
           ORDER BY c.first_observed_at, c.id""",
        (org_id,),
    ).fetchall()
    today = conn.execute('SELECT CURRENT_DATE AS today').fetchone()['today']
    candidates = infer_relationships(dependencies, allocations, commitments, today=today)
    task_ids = sorted({r[f] for c in candidates for r in c['evidence_refs']
                       if r['kind'] == 'task_dependency' for f in ('source_task_id', 'target_task_id')})
    sources = defaultdict(list)
    orphaned_personal_tasks = set()
    if task_ids:
        rows = conn.execute(
            """SELECT ts.* FROM task_sources ts JOIN tasks t ON t.id = ts.task_id
               JOIN projects p ON p.id = t.project_id
               WHERE p.org_id = %s AND ts.task_id = ANY(%s::uuid[]) ORDER BY ts.id""", (org_id, task_ids),
        ).fetchall()
        for r in rows:
            # Deleting a message SET NULLs task_sources.inbox_message_id. Do not turn its
            # surviving author/label into public evidence once ownership can no longer be checked.
            message_id = r['source_message_id'] or r['inbox_message_id']
            if not message_id and ('email' in r['source'] or 'calendar' in r['source'] or r['source'] == 'gmail'):
                orphaned_personal_tasks.add(str(r['task_id']))
            ref = dict(source=r['source'], task_id=str(r['task_id']), excerpt=r['label'])
            if message_id:
                ref['message_id'] = str(message_id)
            if r['url']:
                ref['url'] = r['url']
            sources[str(r['task_id'])].append(ref)
    for candidate in candidates:
        if candidate['relationship_type'] != 'dependency':
            continue
        dependency_refs = [
            ref for ref in candidate['evidence_refs']
            if isinstance(ref, dict) and ref.get('kind') == 'task_dependency'
        ]
        source_refs = []
        for ref in dependency_refs:
            source_refs += sources[ref['source_task_id']]
            source_refs += sources[ref['target_task_id']]
        # Preserve every bundled dependency's source provenance; duplicates are harmless but
        # deterministic de-duplication keeps review evidence compact.
        seen = set()
        for ref in source_refs:
            key = json.dumps(ref, sort_keys=True, default=str)
            if key in seen:
                continue
            seen.add(key)
            candidate['evidence_refs'].append(ref)
    candidates = [
        candidate for candidate in candidates
        if candidate['relationship_type'] != 'dependency'
        or not (
            {
                ref[task_field]
                for ref in candidate['evidence_refs']
                if isinstance(ref, dict) and ref.get('kind') == 'task_dependency'
                for task_field in ('source_task_id', 'target_task_id')
            }
            & orphaned_personal_tasks
        )
    ]
    for c in candidates:
        c["identity_key"] = c["inference_key"]
        c["inference_key"] = _key(c["identity_key"], c["evidence_refs"])
    return candidates


_PERSONAL_KINDS = ('email', 'calendar', 'gmail')


def still_confirmed(conn, org_id: str, confirmed_refs: list, live_refs: list) -> bool:
    """Whether a confirmed connection still stands on newer evidence for the same link.

    It does when every piece of evidence the reviewer confirmed is still there, unchanged, and the
    only additions are shared sources on the same tasks: a Teams or Slack message, or a plan row,
    such as the message behind a date change someone just approved. Without this, approving a
    change on the upstream task would quietly disconnect the very link it should travel along.
    A changed or missing piece of confirmed evidence, a new dependency, or anything from one
    person's own mail or calendar still needs a fresh review.
    """
    confirmed_refs, live_refs = list(confirmed_refs or []), list(live_refs or [])
    if any(ref not in live_refs for ref in confirmed_refs):
        return False
    added = [ref for ref in live_refs if ref not in confirmed_refs]
    for ref in added:
        if not isinstance(ref, dict) or ref.get('kind') or not ref.get('task_id'):
            return False  # only task-source evidence may be added
        if any(k in str(ref.get('source') or '') for k in _PERSONAL_KINDS):
            return False
    message_ids = [str(ref['message_id']) for ref in added if ref.get('message_id')]
    if message_ids and conn.execute(
            "SELECT 1 FROM inbox_messages WHERE org_id = %s AND id = ANY(%s::uuid[]) AND is_personal LIMIT 1",
            (org_id, message_ids)).fetchone():
        return False
    return True


def refresh_execution_graph(conn, org_id: str) -> int:
    """Persist new inferences and narrow Today proposals; never write verified relationships.

    An org transaction lock serializes overlapping refreshes. Missing evidence only suspends
    observation, preserving the inference, review and first/last sightings for later inspection.
    """
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ('execution-graph:' + org_id,))
        candidates = observe_relationships(conn, org_id)
        keys = [c['inference_key'] for c in candidates]
        conn.execute(
            "UPDATE execution_graph_relationships SET currently_observed = false "
            "WHERE org_id = %s AND NOT (inference_key = ANY(%s::text[]))", (org_id, keys),
        )
        rejected = {r['identity_key'] for r in conn.execute(
            "SELECT identity_key FROM execution_graph_relationships WHERE org_id = %s AND status = 'rejected'",
            (org_id,),
        ).fetchall()}
        verified: dict[str, list] = {}
        for r in conn.execute(
            "SELECT id, identity_key, evidence_refs FROM execution_graph_relationships WHERE org_id = %s "
            "AND status = 'verified'", (org_id,),
        ).fetchall():
            verified.setdefault(r['identity_key'], []).append(r)
        created = 0
        for c in candidates:
            if c['identity_key'] in rejected:
                conn.execute(
                    "UPDATE execution_graph_relationships SET last_observed_at = now(), currently_observed = true "
                    "WHERE org_id = %s AND inference_key = %s", (org_id, c['inference_key']),
                )
                continue
            standing = next((v for v in verified.get(c['identity_key'], [])
                             if still_confirmed(conn, org_id, v['evidence_refs'], c['evidence_refs'])), None)
            if standing is not None:
                # Already confirmed; the new evidence is shared and only adds to it. Not a new review.
                conn.execute(
                    "UPDATE execution_graph_relationships SET last_observed_at = now(), currently_observed = true "
                    "WHERE id = %s", (standing['id'],),
                )
                continue
            row = conn.execute(
                """INSERT INTO execution_graph_relationships
                   (org_id, source_project_id, target_project_id, relationship_type, identity_key, inference_key,
                    description, evidence_refs, confidence)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
                   ON CONFLICT (org_id, inference_key) DO NOTHING RETURNING id""",
                (org_id, c['source_project_id'], c['target_project_id'], c['relationship_type'],
                 c['identity_key'], c['inference_key'], c['description'], json.dumps(c['evidence_refs']), c['confidence']),
            ).fetchone()
            if row is None:
                conn.execute(
                    "UPDATE execution_graph_relationships SET last_observed_at = now(), currently_observed = true "
                    "WHERE org_id = %s AND inference_key = %s", (org_id, c['inference_key']),
                )
                continue
            create_state_change_proposal(
                conn, org_id=org_id, project_id=c['source_project_id'], target_type=TARGET_TYPE,
                target_id=str(row['id']), field_name='create',
                proposed_value={k: c[k] for k in ('source_project_id', 'target_project_id', 'relationship_type', 'inference_key')},
                rationale=c['description'], assumptions=c['assumptions'], evidence_refs=c['evidence_refs'],
                confidence=c['confidence'], proposed_by='execution_graph_v1',
            )
            created += 1
    return created


def confirm_relationship(conn, proposal: dict, reviewed_by: str) -> dict:
    """Typed acceptance handler; called inside accept_state_change_proposal's transaction.

    Re-read the underlying evidence even if the worker hasn't refreshed. A deleted dependency,
    finished task, changed identity or expired allocation cannot be confirmed from an old card.
    """
    from pmo_agents.state_change_execution import InvalidProposalError, StaleProposalError

    row = conn.execute(
        "SELECT * FROM execution_graph_relationships WHERE id = %s AND org_id = %s FOR UPDATE",
        (proposal['target_id'], proposal['org_id']),
    ).fetchone()
    if row is None or row['status'] != 'inferred' or not reviewed_by.strip():
        raise InvalidProposalError('This possible connection is no longer available for confirmation.')
    rejected = conn.execute(
        "SELECT 1 FROM execution_graph_relationships WHERE org_id = %s AND identity_key = %s AND status = 'rejected'",
        (row['org_id'], row['identity_key']),
    ).fetchone()
    if rejected:
        raise InvalidProposalError('This connection has been kept separate by a reviewer.')
    expected = {k: str(row[k]) for k in ('source_project_id', 'target_project_id', 'relationship_type', 'inference_key')}
    if proposal['proposed_value'] != expected or str(proposal['project_id']) != str(row['source_project_id']):
        raise InvalidProposalError('The proposal does not match the observed connection.')
    observed = observe_relationships(conn, str(proposal['org_id']))
    live = {c['inference_key']: c for c in observed}
    if row['inference_key'] not in live:
        # The stable identity still exists, but its evidence-version key changed. Treat that as a
        # fresh-review requirement rather than incorrectly saying the relationship disappeared.
        if any(c.get('identity_key') == row['identity_key'] for c in observed):
            raise StaleProposalError('The supporting evidence has changed; this connection needs a fresh review.')
        raise StaleProposalError('The latest evidence no longer supports this connection.')
    # New personal evidence must get its own review, rather than being silently added to a confirmed link.
    if live[row['inference_key']]['evidence_refs'] != row['evidence_refs']:
        raise StaleProposalError('The supporting evidence has changed; this connection needs a fresh review.')
    # The confirmed link is project knowledge; the confirmer's own sources behind it stay theirs
    # (source_access.release_own_evidence). The inference keeps its evidence for re-observation.
    evidence = row['evidence_refs']
    if proposal.get('accepted_by_user_id'):
        from pmo_agents.source_access import release_own_evidence
        evidence = release_own_evidence(conn, str(row['org_id']), evidence, proposal['accepted_by_user_id'],
                                        str(proposal['id']))
    directions = [(row['source_project_id'], row['target_project_id'])]
    if row['relationship_type'] in ('shared_resource', 'shared_commitment'):
        directions.append((row['target_project_id'], row['source_project_id']))
    ids = []
    for source, target in directions:
        result = conn.execute(
            """INSERT INTO project_relationships
               (org_id, source_project_id, target_project_id, relationship_type, description,
                evidence_refs, confidence, execution_graph_id)
               VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s) RETURNING id""",
            (row['org_id'], source, target, row['relationship_type'], row['description'],
             json.dumps(evidence), row['confidence'], row['id']),
        ).fetchone()
        ids.append(str(result['id']))
    conn.execute(
        "UPDATE execution_graph_relationships SET status = 'verified', reviewed_by = %s, reviewed_at = now(), "
        "currently_observed = true, last_observed_at = now() WHERE id = %s AND org_id = %s",
        (reviewed_by, row['id'], row['org_id']),
    )
    return {'relationship_ids': ids}


def record_relationship_review(conn, proposal: dict, status: str, reviewed_by: str, reason: str | None) -> None:
    """Keep graph review state and append-only decision history in the proposal's transaction."""
    row = conn.execute(
        "SELECT * FROM execution_graph_relationships WHERE id = %s AND org_id = %s FOR UPDATE",
        (proposal['target_id'], proposal['org_id']),
    ).fetchone()
    if not row or not reviewed_by.strip():
        raise ValueError('The connection or reviewer is missing.')
    if status == 'accepted' and row['status'] != 'verified':
        raise ValueError('Confirm relationships through the typed acceptance path.')
    if status != 'accepted' and row['status'] != 'inferred':
        raise ValueError('This connection has already been reviewed.')
    graph_status = {'accepted': 'verified', 'rejected': 'rejected', 'deferred': 'inferred'}[status]
    conn.execute(
        "UPDATE execution_graph_relationships SET status = %s, reviewed_by = %s, reviewed_at = now(), "
        "review_reason = %s WHERE id = %s AND org_id = %s",
        (graph_status, reviewed_by, reason, row['id'], row['org_id']),
    )
    # An accepted connection's decision carries the evidence the confirmed link was given, so a
    # project manager's own sources stay theirs here too.
    confirmed = conn.execute(
        "SELECT evidence_refs FROM project_relationships WHERE org_id = %s AND execution_graph_id = %s "
        "ORDER BY created_at DESC LIMIT 1", (row['org_id'], row['id']),
    ).fetchone() if status == 'accepted' else None
    create_decision(
        conn, org_id=str(row['org_id']), project_id=str(row['source_project_id']),
        decision_text=f"Connection {status}: {row['description']}", actor=reviewed_by, rationale=reason,
        evidence_refs=confirmed['evidence_refs'] if confirmed else row['evidence_refs'],
        linked_change_proposal_ids=[str(proposal['id'])],
    )
