"""Bounded semantic claims: normalize evidence, preserve attribution, compare deterministically.

A claim is an interpretation, including one extracted from an authoritative speaker's message.
Neither the speaker's metadata nor confidence chooses a winner or authorizes a state change.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import re
import uuid

ALIASES = {
    'target_date': 'target_completion_date', 'customer_commitment_date': 'committed_delivery_date',
    'earliest_delivery': 'earliest_delivery_date', 'budget_limit': 'approved_budget',
    'completion_percentage': 'percent_complete',
}
DATE_PREDICATES = {'due_date', 'planned_start_date', 'target_completion_date', 'earliest_delivery_date', 'committed_delivery_date'}
HOUR_PREDICATES = {'available_hours_per_week', 'required_hours_per_week'}
BUDGET_PREDICATES = {'budget_estimate', 'approved_budget'}
PERCENT_PREDICATES = {'percent_complete'}
TEXT_PREDICATES = {'owner', 'project_name'}
CONTROLLED_PREDICATES = {'status', 'approval_status', 'readiness_status', 'availability_status'}
PREDICATES = sorted(
    DATE_PREDICATES | HOUR_PREDICATES | BUDGET_PREDICATES | PERCENT_PREDICATES
    | TEXT_PREDICATES | CONTROLLED_PREDICATES
)
STATUS_ALIASES = {
    'complete': 'done', 'completed': 'done', 'finished': 'done', 'done': 'done',
    'in progress': 'in_progress', 'started': 'in_progress', 'not started': 'not_started',
    'todo': 'not_started', 'to do': 'not_started', 'blocked': 'blocked',
    'on hold': 'on_hold', 'hold': 'on_hold', 'paused': 'on_hold',
    'cancelled': 'cancelled', 'canceled': 'cancelled',
}
CONTROLLED_ALIASES = {
    'approval_status': {
        'approved': 'approved', 'pending': 'pending', 'pending approval': 'pending',
        'awaiting approval': 'pending', 'rejected': 'rejected', 'declined': 'rejected',
    },
    'readiness_status': {
        'ready': 'ready', 'ready to launch': 'ready', 'ready to release': 'ready',
        'not ready': 'not_ready', 'unready': 'not_ready',
        'blocked': 'blocked', 'waiting': 'waiting',
    },
    'availability_status': {
        'available': 'available', 'unavailable': 'unavailable',
        'out of office': 'unavailable', 'ooo': 'unavailable',
        'partially available': 'partial', 'limited availability': 'partial',
    },
}


def fingerprint(*values) -> str:
    return sha256(json.dumps(values, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


_BUDGET_RE = re.compile(
    r'^(?:(USD|EUR|GBP|US[$]|[$]|€|£) *)?([0-9]+(?:[.][0-9]+)?) *([kKmM])? *(USD|EUR|GBP)?$'
)
_CURRENCY = {'$': 'USD', 'US$': 'USD', 'USD': 'USD', '€': 'EUR', 'EUR': 'EUR', '£': 'GBP', 'GBP': 'GBP'}


def _normalize_budget(text: str) -> str | None:
    """Canonicalize simple explicit budget amounts without guessing currency.

    "$500k" and "USD 500,000" become the same value. A bare amount stays currency-neutral, so it
    does not silently become equal to a USD/EUR/GBP claim. Narrative estimates keep their old text
    normalization rather than being discarded.
    """
    match = _BUDGET_RE.fullmatch(text.replace(',', '').strip())
    if not match:
        return None
    prefix, number, multiplier, suffix = match.groups()
    prefix_currency = _CURRENCY.get(prefix) if prefix else None
    suffix_currency = _CURRENCY.get(suffix) if suffix else None
    if prefix_currency and suffix_currency and prefix_currency != suffix_currency:
        return None
    try:
        amount = Decimal(number)
    except InvalidOperation:
        return None
    if multiplier:
        amount *= Decimal(1000 if multiplier.casefold() == 'k' else 1000000)
    if not amount.is_finite() or amount < 0 or amount > Decimal('1000000000000000'):
        return None
    if amount == amount.to_integral():
        display = f"{int(amount):,}"
    else:
        display = f"{amount:,.2f}".rstrip('0').rstrip('.')
    currency = prefix_currency or suffix_currency
    return f"{currency} {display}" if currency else display


_PERCENT_RE = re.compile(r'^([0-9]+(?:[.][0-9]+)?) *(%|percent)$', re.IGNORECASE)


def _normalize_percent(text: str) -> str | None:
    """Normalize only explicit percentages; vague progress language stays unsupported."""
    match = _PERCENT_RE.fullmatch(text.strip())
    if not match:
        return None
    try:
        value = Decimal(match.group(1))
    except InvalidOperation:
        return None
    if not value.is_finite() or value < 0 or value > 100:
        return None
    normalized = format(value.normalize(), 'f') if value else '0'
    return f"{normalized}%"

def _budget_parts(value) -> tuple[str | None, Decimal] | None:
    """Comparable currency and amount, only for safely canonicalizable explicit budget values."""
    canonical = _normalize_budget(str(value))
    if canonical is None:
        return None
    match = _BUDGET_RE.fullmatch(canonical.replace(',', '').strip())
    if not match:
        return None
    prefix, number, multiplier, suffix = match.groups()
    currency = _CURRENCY.get(prefix) if prefix else _CURRENCY.get(suffix) if suffix else None
    amount = Decimal(number)
    if multiplier:
        amount *= Decimal(1000 if multiplier.casefold() == 'k' else 1000000)
    return currency, amount


def normalize_claim(predicate: str, value, *, period_start: str | None = None, period_end: str | None = None) -> dict | None:
    """None means unsupported or ambiguous, not a claim of missing/false/zero.

    Dates need an explicit year; hours are finite nonnegative decimals and require an exact period.
    Unknown status labels, relative dates, structured objects and mixed-unit text stay unnormalized.
    """
    predicate = ALIASES.get(predicate, predicate)
    if value is None or isinstance(value, (bool, dict, list)):
        return None
    text = ' '.join(str(value).split())
    if not text:
        return None
    scope = 'current'
    if period_start or period_end:
        try:
            start, end = date.fromisoformat(period_start or ''), date.fromisoformat(period_end or '')
        except ValueError:
            return None
        if end < start:
            return None
        scope = f'{start}/{end}'
    if predicate in DATE_PREDICATES:
        parsed = None
        for fmt in ('%Y-%m-%d', '%B %d, %Y', '%b %d, %Y', '%d %B %Y', '%d %b %Y'):
            try:
                parsed = datetime.strptime(text, fmt).date().isoformat()
                break
            except ValueError:
                pass
        if parsed is None:
            return None
        kind, normalized = 'date', parsed
    elif predicate == 'status':
        normalized = STATUS_ALIASES.get(text.casefold().replace('_', ' '))
        if normalized is None:
            return None
        kind = 'status'
    elif predicate in CONTROLLED_ALIASES:
        normalized = CONTROLLED_ALIASES[predicate].get(text.casefold().replace('_', ' '))
        if normalized is None:
            return None
        kind = 'status'
    elif predicate in HOUR_PREDICATES:
        if scope == 'current':
            return None
        try:
            number = Decimal(text)
        except InvalidOperation:
            return None
        if not number.is_finite() or number < 0 or number > 1000000:
            return None
        kind, normalized = 'hours', format(number.normalize(), 'f') if number else '0'
    elif predicate in BUDGET_PREDICATES:
        canonical = _normalize_budget(text)
        if predicate == 'approved_budget' and canonical is None:
            return None
        kind, normalized = 'text', canonical if canonical is not None else text.casefold()
    elif predicate in PERCENT_PREDICATES:
        # Progress changes over time. Compare only evidence that explicitly names the same as-of date;
        # otherwise an older 50% and newer 65% reading would be manufactured into a contradiction.
        if scope == 'current' or not period_start or period_start != period_end:
            return None
        canonical = _normalize_percent(text)
        if canonical is None:
            return None
        kind, normalized = 'text', canonical
    elif predicate in TEXT_PREDICATES:
        kind, normalized = 'text', text.casefold()
    else:
        return None
    return dict(predicate=predicate, normalized_value=normalized, value_type=kind, comparison_scope=scope)


def compare_claims(a: dict, b: dict) -> str | None:
    """Only compare the same org, exact subject and period. A conflict is a question, not a verdict."""
    for field in ('org_id', 'subject_type', 'subject_id', 'comparison_scope'):
        if a.get(field) is None or a.get(field) != b.get(field):
            return None
    pa, pb = a['predicate'], b['predicate']
    va, vb = a['normalized_value'], b['normalized_value']
    if pa == pb:
        return 'value' if va != vb else None
    values = {pa: va, pb: vb}
    if set(values) == {'earliest_delivery_date', 'committed_delivery_date'}:
        return 'delivery_commitment' if values['earliest_delivery_date'] > values['committed_delivery_date'] else None
    if set(values) == {'target_completion_date', 'committed_delivery_date'}:
        return 'commitment_plan_gap' if values['target_completion_date'] > values['committed_delivery_date'] else None
    if set(values) == {'planned_start_date', 'due_date'}:
        return 'schedule_order' if values['planned_start_date'] > values['due_date'] else None
    if set(values) == HOUR_PREDICATES:
        return 'resource_capacity' if Decimal(values['required_hours_per_week']) > Decimal(values['available_hours_per_week']) else None
    if set(values) == BUDGET_PREDICATES:
        estimate = _budget_parts(values['budget_estimate'])
        approved = _budget_parts(values['approved_budget'])
        if estimate is None or approved is None or estimate[0] != approved[0]:
            return None
        return 'budget_constraint' if estimate[1] > approved[1] else None
    return None


def claim_context(claim: dict) -> str:
    return f"Says the {claim['predicate'].replace('_', ' ')} is {claim['value']}"


def source_refs(refs: list | None, inbox_message_id=None) -> list[dict]:
    """Canonicalize inbox_message_id, preserving immutable IDs even if a source is later deleted."""
    out = []
    for raw in refs or []:
        if not isinstance(raw, dict):
            continue
        ref = dict(raw)
        message_id = ref.get('message_id') or ref.get('inbox_message_id')
        if message_id:
            ref['message_id'] = str(uuid.UUID(str(message_id)))
        out.append(ref)
    if inbox_message_id and not any(r.get('message_id') == str(inbox_message_id) for r in out):
        out.append({'message_id': str(uuid.UUID(str(inbox_message_id)))})
    return out


def record_claim(conn, *, org_id: str, project_id: str, subject_type: str, subject_id: str,
                 predicate: str, value, evidence_refs: list, origin_proposal_id: str | None = None,
                 confidence=None, period_start=None, period_end=None) -> str | None:
    """Store an inferred reading. Authority is fetched from the source, never supplied by a model."""
    normalized = normalize_claim(predicate, value, period_start=period_start, period_end=period_end)
    if normalized is None:
        return None
    if subject_type not in ('project', 'task'):
        raise ValueError('unsupported claim subject')
    for identifier in (org_id, project_id, subject_id, origin_proposal_id):
        if identifier is not None:
            uuid.UUID(str(identifier))
    project = conn.execute('SELECT id FROM projects WHERE id = %s AND org_id = %s', (project_id, org_id)).fetchone()
    if project is None:
        raise ValueError('claim project is outside this organization')
    if subject_type == 'project' and str(subject_id) != str(project_id):
        raise ValueError('claim subject is outside this project')
    if subject_type == 'task' and not conn.execute('SELECT id FROM tasks WHERE id = %s AND project_id = %s', (subject_id, project_id)).fetchone():
        raise ValueError('claim task is outside this project')
    if origin_proposal_id and not conn.execute(
        'SELECT id FROM state_change_proposals WHERE id = %s AND org_id = %s AND project_id = %s',
        (origin_proposal_id, org_id, project_id),
    ).fetchone():
        raise ValueError('claim proposal is outside this project')
    refs = source_refs(evidence_refs)
    if not refs:
        return None
    message_ids = sorted({r['message_id'] for r in refs if r.get('message_id')})
    metadata = []
    if message_ids:
        rows = conn.execute(
            'SELECT id, source, actor_role, authority_scope, direct_observation, source_reliability, occurred_at '
            "FROM inbox_messages WHERE org_id = %s AND source_state = 'current' AND access_mode <> 'revoked' "
            "AND (NOT is_personal OR EXISTS (SELECT 1 FROM user_orgs uo WHERE uo.org_id = inbox_messages.org_id "
            "AND uo.user_id = inbox_messages.owner_user_id)) AND id = ANY(%s::uuid[])", (org_id, message_ids),
        ).fetchall()
        if len(rows) != len(message_ids):
            return None  # unknown, deleted, or cross-org source: never turn it into shared evidence
        metadata = [dict(r) for r in rows]
    meeting_ids = sorted({str(uuid.UUID(str(r['meeting_id']))) for r in refs if r.get('meeting_id')})
    if meeting_ids:
        found = conn.execute('SELECT id FROM meeting_records WHERE org_id = %s AND id = ANY(%s::uuid[])', (org_id, meeting_ids)).fetchall()
        if len(found) != len(meeting_ids):
            return None
    origins = message_ids + meeting_ids
    source_key = fingerprint(origins or refs)
    # A new proposal is a new interpretation even if it cites the same source; retries of the same
    # extraction claim are idempotent. Literal evidence is not changed behind a reviewer's back.
    key = fingerprint(subject_type, str(subject_id), normalized, source_key, origin_proposal_id)
    source_kind = next((r['source'] for r in refs if r.get('source')), 'meeting_transcript' if meeting_ids else 'proposal')
    row = conn.execute(
        """INSERT INTO evidence_claims (org_id, project_id, subject_type, subject_id, predicate, normalized_value,
             value_type, comparison_scope, source_key, source_kind, authority_metadata, evidence_refs,
             origin_proposal_id, claim_key, confidence)
           VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s)
           ON CONFLICT (org_id, claim_key) DO UPDATE SET last_observed_at = now(), active = true RETURNING id""",
        (org_id, project_id, subject_type, subject_id, normalized['predicate'], json.dumps(normalized['normalized_value']),
         normalized['value_type'], normalized['comparison_scope'], source_key, source_kind,
         json.dumps({'sources': metadata, 'verification': 'inferred'}, default=str), json.dumps(refs),
         origin_proposal_id, key, confidence),
    ).fetchone()
    return str(row['id'])


def sync_proposal_claims(conn, org_id: str) -> None:
    """Project/task scalar proposals are evidence about a field, never creations or graph edges."""
    conn.execute("UPDATE evidence_claims SET active = false WHERE org_id = %s AND origin_proposal_id IS NOT NULL", (org_id,))
    rows = conn.execute("SELECT * FROM state_change_proposals WHERE org_id = %s AND status = 'open' "
                        "AND target_type IN ('project', 'task') AND field_name <> 'create' ORDER BY created_at", (org_id,)).fetchall()
    for p in rows:
        if not p['project_id']:
            continue
        try:
            refs = source_refs(p['evidence_refs'], p['inbox_message_id'])
            # Legacy proposals may have only a rationale. Preserve that provenance explicitly.
            if not refs:
                refs = [{'source': 'proposal', 'excerpt': p['rationale']}]
            record_claim(conn, org_id=org_id, project_id=str(p['project_id']), subject_type=p['target_type'],
                         subject_id=str(p['target_id'] or p['project_id']), predicate=p['field_name'],
                         value=p['proposed_value'], evidence_refs=refs, origin_proposal_id=str(p['id']), confidence=p['confidence'])
        except ValueError:
            # A deleted target or malformed legacy reference must not block unrelated evidence.
            continue


def snapshot(claim: dict) -> dict:
    return dict(claim_id=str(claim['id']), predicate=claim['predicate'], value=claim['normalized_value'],
                proposal_id=str(claim['origin_proposal_id']) if claim['origin_proposal_id'] else None,
                source=claim['source_kind'], authority_metadata=claim['authority_metadata'],
                comparison_scope=claim['comparison_scope'], evidence_refs=claim['evidence_refs'])


def conflict_explanation(kind: str, a: dict, b: dict) -> str:
    values = {a['predicate']: a['normalized_value'], b['predicate']: b['normalized_value']}
    if kind == 'delivery_commitment':
        return (f"Earliest delivery is {values['earliest_delivery_date']}, after the customer commitment of "
                f"{values['committed_delivery_date']}. Review delivery options and the commitment with the owners; "
                "both statements can be accurate, so choosing one value would not resolve the gap.")
    if kind == 'commitment_plan_gap':
        return (f"The current target is {values['target_completion_date']}, after the customer commitment of "
                f"{values['committed_delivery_date']}. Review the customer promise and delivery plan with the owners; "
                "both statements can be accurate, so choosing one value would not resolve the gap.")
    if kind == 'schedule_order':
        return (f"Planned start is {values['planned_start_date']}, after the due date of {values['due_date']}. "
                "Review the task dates and their source evidence before changing the plan.")
    if kind == 'resource_capacity':
        return (f"Required capacity is {values['required_hours_per_week']} hours/week but available capacity is "
                f"{values['available_hours_per_week']} hours/week for {a['comparison_scope']}. "
                "Confirm the workload, capacity and period with the owners before changing allocations.")
    if kind == 'budget_constraint':
        return (f"The current budget estimate is {values['budget_estimate']}, above the approved budget of "
                f"{values['approved_budget']}. Review scope, estimate and approval evidence with the owners; "
                "both statements can be accurate, so resolving the gap does not choose or rewrite either amount.")
    return ''


def detect_claim_conflicts(conn, org_id: str) -> int:
    """One reviewable value cluster per subject/predicate/scope; hard constraints stay pairwise.

    An unresolved same-field disagreement expands as new sources appear instead of producing N²
    cards. A resolved/dismissed cluster is historical: later evidence creates a fresh review.
    """
    with conn.transaction():
        conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', ('claim-conflicts:' + org_id,))
        sync_proposal_claims(conn, org_id)
        claims = conn.execute(
            'SELECT * FROM evidence_claims WHERE org_id = %s AND active ORDER BY first_observed_at, id',
            (org_id,),
        ).fetchall()
        groups = {}
        for claim in claims:
            groups.setdefault(
                (claim['subject_type'], claim['subject_id'], claim['comparison_scope']),
                [],
            ).append(dict(claim))

        created = 0
        for rows in groups.values():
            # Same-predicate disagreements are one claim set, not one record per pair.
            by_predicate = {}
            for claim in rows:
                by_predicate.setdefault(claim['predicate'], []).append(claim)
            for predicate, predicate_rows in by_predicate.items():
                distinct_values = {json.dumps(row['normalized_value'], sort_keys=True, default=str)
                                   for row in predicate_rows}
                if len(distinct_values) < 2:
                    continue
                snapshots = [snapshot(row) for row in predicate_rows]
                claim_ids = sorted(str(row['id']) for row in predicate_rows)
                key = fingerprint(
                    'value' if len(claim_ids) == 2 else 'value_cluster',
                    *claim_ids,
                )
                refs = [{'claim_id': item['claim_id']} for item in snapshots]
                refs += [{'proposal_id': item['proposal_id']} for item in snapshots if item['proposal_id']]
                severity = (
                    'high' if predicate_rows[0]['value_type'] == 'date' or predicate in BUDGET_PREDICATES
                    else 'medium'
                )
                subject_type = f"{predicate_rows[0]['subject_type']}.{predicate}"
                subject_key = str(predicate_rows[0]['subject_id'])
                first, second = snapshots[0], snapshots[1]

                exact = conn.execute(
                    'SELECT id FROM contradiction_records WHERE org_id = %s AND comparison_key = %s',
                    (org_id, key),
                ).fetchone()
                if exact:
                    conn.execute(
                        """UPDATE contradiction_records
                           SET claim_a = %s::jsonb, claim_b = %s::jsonb, claim_set = %s::jsonb,
                               evidence_refs = %s::jsonb, severity = %s, last_observed_at = now()
                           WHERE id = %s""",
                        (json.dumps(first), json.dumps(second), json.dumps(snapshots),
                         json.dumps(refs), severity, exact['id']),
                    )
                    continue

                # An unresolved cluster may absorb newly observed claims. Human-reviewed history is
                # never rewritten; new evidence after resolution/dismissal opens a new record.
                open_cluster = conn.execute(
                    """SELECT id FROM contradiction_records
                       WHERE org_id = %s AND status = 'open' AND conflict_type = 'value'
                         AND project_id = %s AND subject_type = %s AND subject_key = %s
                         AND COALESCE(claim_a->>'comparison_scope', 'current') = %s
                       ORDER BY created_at DESC, id DESC LIMIT 1""",
                    (org_id, predicate_rows[0]['project_id'], subject_type, subject_key,
                     predicate_rows[0]['comparison_scope']),
                ).fetchone()
                if open_cluster:
                    conn.execute(
                        """UPDATE contradiction_records
                           SET comparison_key = %s, claim_a = %s::jsonb, claim_b = %s::jsonb,
                               claim_set = %s::jsonb, evidence_refs = %s::jsonb, severity = %s,
                               last_observed_at = now()
                           WHERE id = %s""",
                        (key, json.dumps(first), json.dumps(second), json.dumps(snapshots),
                         json.dumps(refs), severity, open_cluster['id']),
                    )
                    continue

                # Preserve the pre-semantic two-proposal record when it represents this exact pair.
                legacy = None
                if len(predicate_rows) == 2 and all(row['origin_proposal_id'] for row in predicate_rows):
                    a, b = predicate_rows
                    legacy = conn.execute(
                        """SELECT id FROM contradiction_records
                           WHERE org_id = %s AND comparison_key IS NULL
                             AND ((claim_a->>'proposal_id' = %s AND claim_b->>'proposal_id' = %s)
                               OR (claim_a->>'proposal_id' = %s AND claim_b->>'proposal_id' = %s))
                           LIMIT 1""",
                        (org_id, str(a['origin_proposal_id']), str(b['origin_proposal_id']),
                         str(b['origin_proposal_id']), str(a['origin_proposal_id'])),
                    ).fetchone()
                if legacy:
                    conn.execute(
                        """UPDATE contradiction_records
                           SET comparison_key = %s, claim_a = %s::jsonb, claim_b = %s::jsonb,
                               claim_set = %s::jsonb, evidence_refs = %s::jsonb, severity = %s,
                               last_observed_at = now()
                           WHERE id = %s""",
                        (key, json.dumps(first), json.dumps(second), json.dumps(snapshots),
                         json.dumps(refs), severity, legacy['id']),
                    )
                    continue

                conn.execute(
                    """INSERT INTO contradiction_records
                       (org_id, project_id, subject_type, subject_key, claim_a, claim_b, claim_set,
                        evidence_refs, severity, conflict_type, comparison_key, explanation)
                       VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb,
                               %s, 'value', %s, '')""",
                    (org_id, predicate_rows[0]['project_id'], subject_type, subject_key,
                     json.dumps(first), json.dumps(second), json.dumps(snapshots), json.dumps(refs),
                     severity, key),
                )
                created += 1

            # Cross-predicate constraints remain one record per meaningful constraint pair.
            for i, a in enumerate(rows):
                for b in rows[i + 1:]:
                    if a['predicate'] == b['predicate']:
                        continue
                    kind = compare_claims(a, b)
                    if not kind:
                        continue
                    key = fingerprint(kind, *sorted((str(a['id']), str(b['id']))))
                    existing = conn.execute(
                        'SELECT id FROM contradiction_records WHERE org_id = %s AND comparison_key = %s',
                        (org_id, key),
                    ).fetchone()
                    if existing:
                        conn.execute(
                            'UPDATE contradiction_records SET last_observed_at = now() WHERE id = %s',
                            (existing['id'],),
                        )
                        continue
                    ca, cb = snapshot(a), snapshot(b)
                    refs = [{'claim_id': ca['claim_id']}, {'claim_id': cb['claim_id']}]
                    refs += [{'proposal_id': item['proposal_id']} for item in (ca, cb) if item['proposal_id']]
                    conn.execute(
                        """INSERT INTO contradiction_records
                           (org_id, project_id, subject_type, subject_key, claim_a, claim_b, claim_set,
                            evidence_refs, severity, conflict_type, comparison_key, explanation)
                           VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb,
                                   %s, %s, %s, %s)""",
                        (org_id, a['project_id'], f"{a['subject_type']}.{a['predicate']}",
                         str(a['subject_id']), json.dumps(ca), json.dumps(cb),
                         json.dumps([ca, cb]), json.dumps(refs), 'high', kind, key,
                         conflict_explanation(kind, a, b)),
                    )
                    created += 1
        return created


def record_conflict_review(conn, *, org_id: str, contradiction_id: str, status: str, actor: str, reason: str | None) -> None:
    """Record a human's resolution/dismissal of the question, without changing either claim to truth."""
    with conn.transaction():
        _record_conflict_review(conn, org_id=org_id, contradiction_id=contradiction_id,
                                status=status, actor=actor, reason=reason)


def _record_conflict_review(conn, *, org_id: str, contradiction_id: str, status: str, actor: str, reason: str | None) -> None:
    from pmo_agents.decisions import create_decision
    if status not in ('open', 'resolved', 'dismissed'):
        return
    row = conn.execute('SELECT * FROM contradiction_records WHERE id = %s AND org_id = %s FOR UPDATE', (contradiction_id, org_id)).fetchone()
    if not row:
        raise ValueError('contradiction not found')
    if row['status'] == status:
        return
    if status == 'resolved' and not (reason or '').strip():
        raise ValueError('Explain how the source conflict was resolved before marking this resolved.')
    refs, proposal_ids = [{'contradiction_id': contradiction_id}], []
    claims = list(row.get('claim_set') or []) or [row['claim_a'], row['claim_b']]
    for claim in claims:
        refs += [ref for ref in (claim.get('evidence_refs') or []) if ref not in refs]
        if claim.get('proposal_id') and claim['proposal_id'] not in proposal_ids:
            proposal_ids.append(claim['proposal_id'])
            proposal = conn.execute(
                'SELECT evidence_refs, inbox_message_id FROM state_change_proposals WHERE id = %s AND org_id = %s',
                (claim['proposal_id'], org_id),
            ).fetchone()
            if proposal:
                refs += [
                    ref for ref in source_refs(proposal['evidence_refs'], proposal['inbox_message_id'])
                    if ref not in refs
                ]
    conn.execute("UPDATE contradiction_records SET status = %s, resolved_at = CASE WHEN %s = 'open' THEN NULL ELSE now() END "
                 'WHERE id = %s AND org_id = %s', (status, status, contradiction_id, org_id))
    create_decision(conn, org_id=org_id, project_id=str(row['project_id']) if row['project_id'] else None,
                    decision_text=f'Source conflict {"reopened" if status == "open" else status}', actor=actor, rationale=reason,
                    evidence_refs=refs, linked_change_proposal_ids=proposal_ids)
