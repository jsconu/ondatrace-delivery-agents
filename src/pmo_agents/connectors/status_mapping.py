"""Deterministic external-status translation -- no DB, no LLM. External tools have their own status
vocabularies (Jira's "To Do"/"In Progress"/"Done", etc.) that must map onto this codebase's own
implicit task-status vocabulary that Status/Risk Agents' rubrics already depend on
(not_started_statuses/blocked_statuses/task_done_statuses -- see status_agent/rubric.py).
"""

from __future__ import annotations


def map_external_status(external_status: str, status_mapping: dict[str, str]) -> tuple[str, bool]:
    """Returns (local_status, was_recognized). An unrecognized external_status passes through
    VERBATIM as local_status -- never mapped to a done-like or blocked-like bucket by guesswork.
    Status/Risk's rubric only buckets statuses it recognizes from its own configured lists and
    treats everything else as the conservative in-progress-like default, so an unrecognized string
    can never masquerade as done. Callers should surface was_recognized=False occurrences (see
    connectors.tools.log_unmapped_statuses) so an unmapped status stays visible, never silently lost.
    """
    if external_status in status_mapping:
        return status_mapping[external_status], True
    return external_status, False
