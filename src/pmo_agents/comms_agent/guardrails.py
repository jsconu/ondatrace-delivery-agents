"""Deterministic guardrail layer — no DB, no LLM. Unlike Status/Risk's rubric (which computes the
very content the LLM is barred from touching), this agent's entire output IS free-text prose, so
there's no non-LLM classification to compute instead. What this module computes is a
*precondition on save*: which findings the model must correctly self-report before `save_draft`
is allowed to persist, cross-validated against the real source data — reject with an error, never
silently correct, so a wrong self-report can never produce a misrepresenting saved draft.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class SeverityAcknowledgmentRequirement:
    required: bool
    findings: list[dict] = field(default_factory=list)  # {"source_type", "source_id", "classification"}


def requires_severity_acknowledgment(source_records: list[dict]) -> SeverityAcknowledgmentRequirement:
    """Triggers: a status record with overall_status == "off_track"; a risk record with
    severity in ("high", "critical") that's still_open (a closed risk needs no acknowledgment --
    nothing left to soften); an issue record with severity in ("high", "critical") that's still
    status == "open" (same shape as the risk trigger, against issue_log's status enum instead of
    still_open); a portfolio record with a non-empty attention_needed (deliberately generic/
    conservative pending a real Portfolio Agent)."""
    findings = []
    for r in source_records:
        source_type = r.get("source_type")
        if source_type == "status" and r.get("overall_status") == "off_track":
            findings.append(
                {"source_type": "status", "source_id": r["source_id"], "classification": "off_track"}
            )
        elif source_type == "risk" and r.get("severity") in ("high", "critical") and r.get("still_open") is True:
            findings.append(
                {"source_type": "risk", "source_id": r["source_id"], "classification": r["severity"]}
            )
        elif source_type == "issue" and r.get("severity") in ("high", "critical") and r.get("status") == "open":
            findings.append(
                {"source_type": "issue", "source_id": r["source_id"], "classification": r["severity"]}
            )
        elif source_type == "portfolio" and r.get("attention_needed"):
            findings.append(
                {"source_type": "portfolio", "source_id": r["source_id"], "classification": "attention_needed"}
            )
    return SeverityAcknowledgmentRequirement(required=bool(findings), findings=findings)


def validate_acknowledgment(
    requirement: SeverityAcknowledgmentRequirement, acknowledged_findings: list[dict] | None
) -> tuple[bool, str | None]:
    """Exact match by (source_type, source_id) -> classification string -- no fuzzy/similarity
    matching. This is checking whether the model correctly repeated a known, exact classification
    word, not judging paraphrase similarity, so exact match is the right tool here."""
    if not requirement.required:
        return True, None
    if not acknowledged_findings:
        return False, "acknowledged_findings is required but missing"

    ack_by_key = {
        (a.get("source_type"), a.get("source_id")): a.get("classification") for a in acknowledged_findings
    }
    for f in requirement.findings:
        key = (f["source_type"], f["source_id"])
        if key not in ack_by_key:
            return False, (
                f"missing acknowledgment for {f['source_type']} {f['source_id']} "
                f"(expected classification '{f['classification']}')"
            )
        if ack_by_key[key] != f["classification"]:
            return False, (
                f"wrong classification for {f['source_type']} {f['source_id']}: "
                f"expected '{f['classification']}', got '{ack_by_key[key]}'"
            )
    return True, None


def derive_project_id(source_records: list[dict]) -> str | None:
    """status/risk records carry project_id; portfolio records don't. A single shared project_id
    across all fetched records -> that id; none, or disagreeing ids (drafting across projects) ->
    None, so the row becomes org-level (comms_drafts' CHECK constraint already permits
    project_id IS NULL as long as org_id is set, which it always is)."""
    project_ids = {r.get("project_id") for r in source_records if r.get("project_id")}
    if len(project_ids) == 1:
        return next(iter(project_ids))
    return None
