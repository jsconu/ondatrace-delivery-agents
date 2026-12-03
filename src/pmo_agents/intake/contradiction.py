"""Deterministic contradiction detection for structured/parseable answer slots.

This is a safety net *underneath* the model's own judgment: the Intake Agent's system prompt also
instructs Claude to call `flag_contradiction` when it notices a semantic contradiction in free
text (e.g. a changed problem statement), which this module can't judge. This module only handles
slots where "prior value" vs "new value" is unambiguous: names, dates, and budget figures — a
plain re-statement or refinement of the same thing should NOT trigger a false positive here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_MULTIPLIERS = {"k": 1_000, "thousand": 1_000, "m": 1_000_000, "million": 1_000_000}


@dataclass
class Contradiction:
    field: str
    prior_value: str
    new_value: str
    reason: str


def _normalize_name(value: str) -> str:
    return " ".join(value.strip().lower().split())


def _parse_money(value: str) -> list[float]:
    figures: list[float] = []
    for match in re.finditer(r"([\d,]+(?:\.\d+)?)\s*(k|m|thousand|million)?", value, re.IGNORECASE):
        number_str, suffix = match.group(1), match.group(2)
        try:
            number = float(number_str.replace(",", ""))
        except ValueError:
            continue
        if suffix:
            number *= _MULTIPLIERS.get(suffix.lower(), 1)
        figures.append(number)
    return figures


def _budget_contradicts(prior_value: str, new_value: str) -> bool:
    prior_figures = _parse_money(prior_value)
    new_figures = _parse_money(new_value)
    if not prior_figures or not new_figures:
        return False
    prior_lo, prior_hi = min(prior_figures), max(prior_figures)
    new_lo, new_hi = min(new_figures), max(new_figures)
    # Contradiction only if the two ranges don't overlap at all (a tightened/widened
    # range that still overlaps the prior estimate is a refinement, not a contradiction).
    return new_hi < prior_lo or new_lo > prior_hi


FIELD_KIND = {
    "budget_estimate": "budget",
    "sponsor": "name",
    "budget_owner": "name",
    "project_name": "name",
    "problem_statement": "free_text",
}


def detect_contradiction(
    field: str, prior_value: str | None, new_value: str, tree_entry: dict
) -> Contradiction | None:
    """Compare a previously confirmed value against a new answer for the same field.

    Returns None for list-type fields (`tree_entry["type"] == "list"`) — additive fields like
    objectives/scope_in aren't "contradicted" by a new item in the deterministic sense; that
    judgment is left to the model. Also returns None for fields explicitly marked "free_text"
    (e.g. problem_statement) — free prose gets naturally reworded/elaborated between turns, and an
    exact-match comparison would false-positive on any rewording. Also returns None if there's no
    confirmed prior value to compare against.
    """
    if not prior_value or not new_value:
        return None
    if tree_entry.get("type") == "list":
        return None

    kind = FIELD_KIND.get(field, "name")
    if kind == "free_text":
        return None

    if kind == "budget":
        if _budget_contradicts(prior_value, new_value):
            return Contradiction(
                field=field,
                prior_value=prior_value,
                new_value=new_value,
                reason="budget figures do not overlap",
            )
        return None

    # kind == "name": exact-ish compare after normalization; a case/whitespace-only
    # difference is not a contradiction, but a different identity is.
    if _normalize_name(prior_value) != _normalize_name(new_value):
        return Contradiction(
            field=field,
            prior_value=prior_value,
            new_value=new_value,
            reason="stated value differs from a previously confirmed value",
        )
    return None
