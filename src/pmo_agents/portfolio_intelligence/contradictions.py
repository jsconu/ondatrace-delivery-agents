"""Contradiction detection for structured claims.

Ondatrace should not silently choose between incompatible claims. It records the disagreement so the
Attention Queue can ask a human to establish the working truth.
"""

from __future__ import annotations

import json

from pmo_agents.state_change_proposals import field_label, format_value


def claims_conflict(a: dict, b: dict) -> bool:
    if a.get("subject_type") != b.get("subject_type"):
        return False
    if a.get("subject_key") != b.get("subject_key"):
        return False
    return a.get("value") != b.get("value")


def record_contradiction(
    conn,
    *,
    org_id: str,
    subject_type: str,
    subject_key: str,
    claim_a: dict,
    claim_b: dict,
    project_id: str | None = None,
    evidence_refs: list | None = None,
    severity: str = "medium",
) -> str:
    if not claims_conflict(
        {"subject_type": subject_type, "subject_key": subject_key, "value": claim_a.get("value")},
        {"subject_type": subject_type, "subject_key": subject_key, "value": claim_b.get("value")},
    ):
        raise ValueError("claims do not conflict")
    row = conn.execute(
        """
        INSERT INTO contradiction_records (
          org_id, project_id, subject_type, subject_key, claim_a, claim_b, evidence_refs, severity
        )
        VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s)
        RETURNING id
        """,
        (
            org_id, project_id, subject_type, subject_key,
            json.dumps(claim_a), json.dumps(claim_b), json.dumps(evidence_refs or []), severity,
        ),
    ).fetchone()
    return str(row["id"])


def _claim_sources(conn, records: list[dict]) -> dict[str, str]:
    """proposal id -> the source its first evidence ref names ('outlook_email'), for the claims in
    `records` that came from a proposal."""
    ids = [
        claim.get("proposal_id")
        for record in records
        for claim in (list(record.get("claim_set") or []) or [record["claim_a"], record["claim_b"]])
        if claim.get("proposal_id")
    ]
    if not ids:
        return {}
    rows = conn.execute(
        "SELECT id, evidence_refs FROM state_change_proposals WHERE id = ANY(%s::uuid[])", (ids,),
    ).fetchall()
    sources = {}
    for row in rows:
        refs = [ref for ref in (row["evidence_refs"] or []) if isinstance(ref, dict) and ref.get("source")]
        if refs:
            sources[str(row["id"])] = refs[0]["source"]
    return sources


def _upper_first(text: str) -> str:
    return text[:1].upper() + text[1:]


_STRUCTURED_SOURCE_PREFIXES = (
    "jira", "smartsheet", "monday", "salesforce", "kantata", "asana",
    "azure_devops", "github", "schedule",
)


def _display_side_key(side: tuple[str | None, str]) -> tuple:
    """Stable presentation order only; it never changes confidence, authority or the working value.

    Put structured work-system evidence before conversational evidence so the same contradiction
    reads consistently across scans, then fall back to source/value text for deterministic ties.
    """
    source, value = side
    normalized = (source or "").casefold()
    structured = 0 if any(normalized.startswith(prefix) for prefix in _STRUCTURED_SOURCE_PREFIXES) else 1
    return structured, normalized, value


def _source_label(source: str) -> str:
    """'outlook_email' -> 'Outlook email', 'meeting_transcript' -> 'a meeting transcript'."""
    words = source.replace("_", " ")
    if source in ("meeting_transcript", "email", "message", "document"):
        return f"{'an' if words[0] in 'aeiou' else 'a'} {words}"
    return _upper_first(words)


_CONSTRAINT_TITLES = {
    'delivery_commitment': 'Delivery misses the commitment',
    'commitment_plan_gap': 'Project plan misses the customer commitment',
    'schedule_order': 'Task starts after its due date',
    'resource_capacity': 'Required capacity exceeds availability',
    'budget_constraint': 'Budget estimate exceeds approved budget',
}


def constraint_title(conflict_type: str) -> str:
    """Shared reviewer-facing name for a structured semantic constraint."""
    return _CONSTRAINT_TITLES.get(conflict_type, 'Conflicting execution constraints')


def describe_contradictions(conn, records: list[dict]) -> dict[str, dict]:
    """contradiction id -> {"headline", "explanation"} in plain language: the project's name
    instead of its id, 'target date' instead of 'project.target_completion_date', and readable
    dates, e.g. "Customer Launch has two target dates: Oct 20, 2026 and Oct 13, 2026"."""
    project_ids = [str(r["project_id"]) for r in records if r.get("project_id")]
    names = {}
    if project_ids:
        names = {
            str(r["id"]): r["project_name"]
            for r in conn.execute(
                "SELECT id, project_name FROM projects WHERE id = ANY(%s::uuid[])", (project_ids,),
            ).fetchall()
        }
    sources = _claim_sources(conn, records)
    described = {}
    for record in records:
        if record.get('conflict_type', 'value') != 'value':
            subject = names.get(str(record.get('project_id')), 'A project')
            title = constraint_title(record['conflict_type'])
            described[str(record['id'])] = {'headline': f'{title}: {subject}', 'explanation': record['explanation']}
            continue
        field = record["subject_type"].split(".", 1)[-1]
        label = field_label(field)
        subject = names.get(str(record.get("project_id")), "A project")
        claims = list(record.get("claim_set") or []) or [record["claim_a"], record["claim_b"]]
        sides = []
        for claim in claims:
            value = format_value(claim.get("value"))
            source = sources.get(str(claim.get("proposal_id"))) or claim.get("source")
            sides.append((source, value))
        sides = sorted(sides, key=_display_side_key)
        if len(sides) == 2:
            (source_a, value_a), (source_b, value_b) = sides
            first = f"{_upper_first(_source_label(source_a))} says {value_a}" if source_a else f"One source says {value_a}"
            second = f"{_source_label(source_b)} says {value_b}" if source_b else f"another says {value_b}"
            headline = f"{subject} has two {label}s: {value_a} and {value_b}"
            explanation = (
                f"{first}; {second}. "
                "Neither is picked automatically until someone confirms the working value."
            )
        else:
            statements = [
                f"{_source_label(source) if source else 'A source'} says {value}"
                for source, value in sides
            ]
            distinct_values = list(dict.fromkeys(value for _, value in sides))
            headline = f"{subject} has {len(distinct_values)} conflicting {label}s across {len(sides)} sources"
            explanation = (
                "; ".join(statements)
                + ". No source is picked automatically until someone confirms the working value."
            )
        described[str(record["id"])] = {"headline": headline, "explanation": explanation}
    return described


def promote_open_contradictions_to_attention(conn, org_id: str) -> int:
    rows = conn.execute(
        "SELECT * FROM contradiction_records WHERE org_id = %s AND status = 'open' ORDER BY created_at",
        (org_id,),
    ).fetchall()
    described = describe_contradictions(conn, [dict(r) for r in rows])
    created = 0
    for row in rows:
        headline = described[str(row["id"])]["headline"]
        explanation = described[str(row["id"])]["explanation"]
        exists = conn.execute(
            "SELECT 1 FROM portfolio_findings WHERE org_id = %s AND finding_type = 'contradiction' "
            "AND evidence_refs @> %s::jsonb LIMIT 1",
            (org_id, json.dumps([{"contradiction_id": str(row["id"])}])),
        ).fetchone()
        if exists:
            continue
        affected = [str(row["project_id"])] if row.get("project_id") else []
        conn.execute(
            """
            INSERT INTO portfolio_findings (
              org_id, finding_type, severity, headline, explanation, affected_project_ids,
              evidence_refs, decision_needed, suggested_action
            )
            VALUES (%s, 'contradiction', %s, %s, %s, %s::jsonb, %s::jsonb, true, %s)
            """,
            (
                org_id, row["severity"], headline, explanation, json.dumps(affected),
                json.dumps([{"contradiction_id": str(row["id"])}]),
                ("Review both constraints with the owners and record how the gap will be addressed."
                 if row.get('conflict_type', 'value') != 'value' else "Establish the working value and record the supporting source."),
            ),
        )
        created += 1
    return created


def detect_proposal_contradictions(conn, org_id: str) -> int:
    """Normalize proposed and source-extracted claims, then compare exact subjects and periods."""
    from pmo_agents.portfolio_intelligence.claims import detect_claim_conflicts
    return detect_claim_conflicts(conn, org_id)
