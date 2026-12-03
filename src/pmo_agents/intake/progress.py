"""Pure, deterministic completion-estimate for the Intake conversation (Phase 52) -- no DB, no
LLM. Never claims precision it doesn't have: the model may combine several fields into one turn or
split one field across several, so this is an honest estimate, not a real turn count.
"""

from __future__ import annotations


def estimate_progress(extracted_state: dict, question_tree: dict) -> dict:
    """A field counts as answered once extracted_state has ANY decision recorded for it --
    confirmed, inferred, or explicitly unconfirmed -- the same completion definition
    finalize_charter itself already uses (intake/tools.py::_finalize_charter via
    validate_for_finalization), not a second, competing one. Uniformly weighted: every field in
    the tree counts equally, required and optional alike."""
    total_fields = sorted(
        {q["field"] for section in question_tree.get("sections", []) for q in section["questions"]}
    )
    answered = [f for f in total_fields if extracted_state.get(f)]
    total = len(total_fields)
    percent_complete = round(100 * len(answered) / total) if total else 0
    return {
        "answered_fields": len(answered),
        "total_fields": total,
        "percent_complete": percent_complete,
        "questions_remaining_estimate": max(total - len(answered), 0),
    }
