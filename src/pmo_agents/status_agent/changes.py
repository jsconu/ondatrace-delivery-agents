"""Change computation against the prior status_reports row: blocker persistence, milestone-status
change tracking, and accomplishments diffing. All deterministic, no LLM, no DB — the prior
report's own stored jsonb is used as memory, so no new schema is needed for any of this.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from pmo_agents.status_agent.rubric import DEFAULT_THRESHOLDS, as_date


@dataclass
class ChangesResult:
    blockers: list[dict] = field(default_factory=list)
    milestone_status: list[dict] = field(default_factory=list)
    accomplishments: list[dict] = field(default_factory=list)


def compute_blockers(
    tasks: list[dict], milestones: list[dict], prior_report: dict | None, now: date | datetime,
    config: dict | None = None,
) -> list[dict]:
    """Blockers are sourced live from tasks.status/project_milestones.status every call — never
    from anything the model asserts — so a still-blocked item reappears automatically every run
    regardless of comms activity. `first_seen_at` is carried forward from the prior report's own
    blockers list (keyed by item_type/item_id) if a match exists, else set to `now` (a fresh
    block, including re-blocking after a prior resolution — correctly a new event, not a
    continuation)."""
    cfg = {**DEFAULT_THRESHOLDS, **(config or {})}
    now_date = as_date(now)

    prior_by_key = {}
    if prior_report:
        for b in prior_report.get("blockers", []):
            prior_by_key[(b["item_type"], b["item_id"])] = b

    def _blocker(item_type: str, item_id: str, title: str, owner) -> dict:
        prior = prior_by_key.get((item_type, item_id))
        first_seen_at = as_date(prior["first_seen_at"]) if prior else now_date
        return {
            "item_type": item_type,
            "item_id": item_id,
            "title": title,
            "owner": owner,
            "first_seen_at": first_seen_at,
            "age_days": (now_date - first_seen_at).days,
        }

    blockers = []
    for t in tasks:
        if t.get("status") in cfg["blocked_statuses"]:
            blockers.append(_blocker("task", str(t["id"]), t.get("title"), t.get("owner")))
    for m in milestones:
        if m.get("status") in cfg["blocked_statuses"]:
            blockers.append(_blocker("milestone", str(m["id"]), m.get("name"), m.get("owner")))
    return blockers


def compute_milestone_status_changes(milestones: list[dict], prior_report: dict | None) -> list[dict]:
    """Each current milestone compared by id against the matching entry in the prior report's own
    stored milestone_status snapshot -- same "prior report as memory" trick as blockers."""
    prior_by_id = {}
    if prior_report:
        for m in prior_report.get("milestone_status", []):
            prior_by_id[m["id"]] = m

    result = []
    for m in milestones:
        prior = prior_by_id.get(str(m["id"]))
        previous_status = prior["status"] if prior else None
        result.append(
            {
                "id": str(m["id"]),
                "name": m.get("name"),
                "status": m.get("status"),
                "previous_status": previous_status,
                "changed": previous_status is None or previous_status != m.get("status"),
            }
        )
    return result


def compute_accomplishments(
    tasks: list[dict], prior_report: dict | None, now: date | datetime, config: dict | None = None,
) -> list[dict]:
    """Deterministic diff against a moving watermark (the prior report's created_at, or a
    bootstrap window on the first run) -- verbatim repetition across runs is structurally
    impossible, not something the model has to remember to avoid."""
    cfg = {**DEFAULT_THRESHOLDS, **(config or {})}

    if prior_report and prior_report.get("created_at"):
        since = prior_report["created_at"]
    else:
        since = now - timedelta(days=cfg["recency_window_days"]) if isinstance(now, datetime) else now

    since_dt = since if isinstance(since, datetime) else datetime.combine(since, datetime.min.time())

    accomplishments = []
    for t in tasks:
        if t.get("status") not in cfg["task_done_statuses"]:
            continue
        updated_at = t.get("updated_at")
        if updated_at is None:
            continue
        if updated_at > since_dt:
            accomplishments.append(
                {"task_id": str(t["id"]), "title": t.get("title"), "done_at": updated_at}
            )
    return accomplishments


def compute_changes(
    tasks: list[dict], milestones: list[dict], prior_report: dict | None, now: date | datetime,
    config: dict | None = None,
) -> ChangesResult:
    return ChangesResult(
        blockers=compute_blockers(tasks, milestones, prior_report, now, config),
        milestone_status=compute_milestone_status_changes(milestones, prior_report),
        accomplishments=compute_accomplishments(tasks, prior_report, now, config),
    )


def fallback_narrative(overall_status: str, blockers: list[dict], accomplishments: list[dict], stale_items: list[dict]) -> str:
    """Templated narrative used when the LLM loop ends without calling save_status_report
    (iteration limit, or the model never got there) -- guarantees a real narrative always exists."""
    def count(items: list, noun: str) -> str:
        return f"{len(items)} {noun}{'' if len(items) == 1 else 's'}"

    label = overall_status.replace("_", " ").capitalize()
    return (
        f"{label}: {count(accomplishments, 'accomplishment')}, {count(blockers, 'blocker')} and "
        f"{count(stale_items, 'stale item')}. A written summary wasn't available for this scan."
    )
