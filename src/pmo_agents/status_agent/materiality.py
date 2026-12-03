"""Whether a fresh status run says anything the last saved report did not.

Used by the background worker to skip the LLM call and the new status_reports row for a project
that has not materially changed. The comparison is between the fresh DETERMINISTIC result (rubric
and change tracking, both already computed before any LLM call) and the last saved report, not between raw
data, so a change caused purely by time passing (a milestone slipping past its date with no new
data) is caught too.

Pure functions, no database and no clock: `now` is a parameter, like the rubric's.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

# A saved report is a heartbeat as well as a record of change: Portfolio marks a project
# "stale_no_recent_data" once its latest report is older than status_staleness_days, so a project
# that is genuinely unchanged must still get a fresh report well before that.
MAX_HEARTBEAT_DAYS = 7

_DIGITS = re.compile(r"\d+")


def heartbeat_days(status_staleness_days: int) -> int:
    """How often an unchanged project still gets a report: at most a week, and never more than half
    of the staleness threshold, so one missed run cannot push a healthy project into "stale"."""
    return max(1, min(MAX_HEARTBEAT_DAYS, status_staleness_days // 2))


def _citation_shape(citation: str) -> str:
    """A citation with its numbers masked. Citations quote counts that tick up daily ("blocked for
    6 days", "slipped 3 day(s)"); compared verbatim, every at-risk project would look changed every
    day. What matters is which things are cited, and that is in the words."""
    return _DIGITS.sub("#", citation)


def material_changes(
    prior_report: dict | None, rubric_result, changes_result, now: datetime, heartbeat: int,
) -> list[str]:
    """Reasons the fresh result should be saved as a new report. Empty means nothing material
    changed and no heartbeat is due, so the caller can skip the LLM and the write."""
    if prior_report is None:
        return ["first report"]

    reasons: list[str] = []

    if rubric_result.overall_status != prior_report["overall_status"]:
        reasons.append(f"status {prior_report['overall_status']} -> {rubric_result.overall_status}")
    if rubric_result.confidence != prior_report.get("confidence"):
        reasons.append("confidence changed")

    fresh_citations = {_citation_shape(c) for c in rubric_result.status_citations}
    saved_citations = {_citation_shape(c) for c in (prior_report.get("status_citations") or [])}
    if fresh_citations != saved_citations:
        reasons.append("citations changed")

    fresh_blockers = {(b["item_type"], str(b["item_id"])) for b in changes_result.blockers}
    saved_blockers = {(b["item_type"], str(b["item_id"])) for b in (prior_report.get("blockers") or [])}
    if fresh_blockers != saved_blockers:
        reasons.append("blockers changed")

    fresh_milestones = {str(m["id"]): m["status"] for m in changes_result.milestone_status}
    saved_milestones = {str(m["id"]): m["status"] for m in (prior_report.get("milestone_status") or [])}
    if fresh_milestones != saved_milestones:
        reasons.append("milestone status changed")

    # Accomplishments are computed as "done since the last saved report", so anything here is new
    # by construction, and skipped runs leave the watermark alone so none are ever lost.
    if changes_result.accomplishments:
        reasons.append("new accomplishments")

    age = now - prior_report["created_at"]
    if age >= timedelta(days=heartbeat):
        reasons.append(f"heartbeat (last report {age.days} days ago)")

    return reasons
