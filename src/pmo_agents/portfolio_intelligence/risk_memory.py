"""Longitudinal summaries over durable risk lifecycle events.

Risk events contain state transitions and evidence fingerprints, not source bodies. This reader is
viewer-scoped by the same project scope as the rest of long-term memory and describes history only;
it does not infer causes, dependencies, or future outcomes.
"""
from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
import json

from pmo_agents.source_access import can_read_evidence_refs


def _key(kind: str, event_ids: list) -> str:
    payload = json.dumps(['risk-memory-v1', kind, sorted(event_ids)], separators=(',', ':'))
    return sha256(payload.encode('utf-8')).hexdigest()


def build_risk_memory(conn, org_id: str, viewer_user_id: str, scope, project_id: str | None, as_of) -> dict:
    rows = conn.execute(
        """SELECT e.id,e.project_id,e.risk_id,e.risk_key,e.event_type,e.severity,e.occurred_at,e.evidence_fingerprint,
                  p.project_name,r.risk_description,r.category,r.lifecycle_status,r.still_open,r.evidence
           FROM longitudinal_risk_events e
           JOIN projects p ON p.id=e.project_id AND p.org_id=e.org_id
           JOIN risk_register r ON r.id=e.risk_id AND r.project_id=e.project_id
           WHERE e.org_id=%s AND e.occurred_at <= %s
             AND (%s OR e.project_id=ANY(%s::uuid[]))
             AND (%s::uuid IS NULL OR e.project_id=%s::uuid)
           ORDER BY e.occurred_at,e.id""",
        (org_id, as_of, scope is None, sorted(scope or []), project_id, project_id),
    ).fetchall()

    by_risk = defaultdict(list)
    visibility = {}
    for row in rows:
        risk_id = str(row['risk_id'])
        if risk_id not in visibility:
            visibility[risk_id] = can_read_evidence_refs(conn, org_id, viewer_user_id, list(row.get('evidence') or []))
        if visibility[risk_id]:
            by_risk[risk_id].append(dict(row))

    patterns = []
    for risk_id, events in by_risk.items():
        first, last = events[0], events[-1]
        opened = next((e for e in events if e['event_type'] == 'opened'), first)
        support_revision = sha256(json.dumps({
            'events': [[e['id'],e['event_type'],e['severity'],e['occurred_at'],e.get('evidence_fingerprint')]
                       for e in events],
            'category': last['category'], 'status': last['lifecycle_status'], 'open': last['still_open'],
        },default=str,sort_keys=True,separators=(',', ':')).encode()).hexdigest()
        age_days = max(0, (as_of - opened['occurred_at']).days)
        reopened = sum(e['event_type'] == 'reopened' for e in events)
        uncertain = sum(e['event_type'] == 'needs_confirmation' for e in events)
        severity_changes = sum(e['event_type'] == 'severity_changed' for e in events)
        resolutions = sum(e['event_type'] == 'resolved' for e in events)
        current_open = bool(last['still_open']) and last['lifecycle_status'] != 'resolved'
        episode_start = next((e['occurred_at'] for e in reversed(events)
                              if e['event_type'] in ('opened', 'reopened')), opened['occurred_at'])
        current_open_days = max(0, (as_of - episode_start).days) if current_open else 0

        kinds = []
        if current_open and current_open_days >= 60:
            kinds.append(('persistent_risk', 'Risk has remained open over time'))
        if reopened:
            kinds.append(('reopened_risk', 'Risk reopened after a recorded resolution'))
        if uncertain >= 2:
            kinds.append(('repeated_uncertainty', 'Risk repeatedly moved to needs confirmation'))
        if severity_changes >= 2:
            kinds.append(('changing_severity', 'Risk severity changed repeatedly'))

        for kind, headline in kinds:
            patterns.append({
                'key': _key(kind, [support_revision]),
                'kind': kind,
                'headline': headline,
                'project_id': str(first['project_id']),
                'project_name': first['project_name'],
                'risk_id': risk_id,
                'risk_key': first['risk_key'],
                'risk_description': first['risk_description'],
                'category': first['category'] or 'uncategorized',
                'current_status': last['lifecycle_status'],
                'age_days': current_open_days,
                'lifetime_days': age_days,
                'episode_started_at': episode_start,
                'current_open_days': current_open_days,
                'current_episode_started_at': episode_start if current_open else None,
                'reopened_count': reopened,
                'needs_confirmation_count': uncertain,
                'severity_change_count': severity_changes,
                'resolution_count': resolutions,
                'first_observed_at': opened['occurred_at'],
                'last_event_at': last['occurred_at'],
                'status': 'observation',
                'confidence_rationale': (
                    'Recorded lifecycle transitions for the same project risk; cause and future '
                    'outcome are not assessed.'
                ),
                'events': events[-8:],
            })

    patterns.sort(key=lambda p: (p['last_event_at'], p['key']), reverse=True)

    grouped = defaultdict(list)
    for p in patterns:
        grouped[(p['kind'], p['category'])].append(p)
    connections = []
    for (kind, category), members in sorted(grouped.items()):
        projects = {}
        keys = []
        for p in members:
            projects[p['project_id']] = p['project_name']
            keys.append(p['key'])
        if len(projects) < 2:
            continue
        connections.append({
            'key': _key('risk-connection', keys),
            'kind': kind,
            'category': category,
            'projects': [{'id': pid, 'name': name} for pid, name in sorted(projects.items())],
            'pattern_keys': keys,
            'status': 'candidate',
            'first_observed_at': min(p['first_observed_at'] for p in members),
            'last_event_at': max(p['last_event_at'] for p in members),
            'confidence_rationale': (
                'The same lifecycle pattern appears in the same broad risk category across '
                'multiple visible projects. Shared cause is unverified.'
            ),
        })
    return {
        'patterns': patterns,
        'connections': connections,
        'event_count': sum(len(events) for events in by_risk.values()),
        'risk_count': len(by_risk),
    }
