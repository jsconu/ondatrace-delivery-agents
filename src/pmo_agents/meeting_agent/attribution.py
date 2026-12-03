"""Which project does a meeting belong to? A cascade of increasingly weak, increasingly expensive
signals -- attendees, then title, then (in agent.py) an LLM choosing from what's left. This module is
the deterministic part: pure functions over already-fetched data, no DB, no LLM.

The bias throughout is toward NOT deciding. A meeting attributed to the wrong project would put
another project's risks and task changes in front of the wrong people, which is worse than asking a
human, so every step resolves only when the evidence is unambiguous and otherwise hands a shortlist
onward. Title similarity alone (no attendee overlap at all) never resolves a meeting -- a similar
name is not evidence the right people were in the room.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from pmo_agents.similarity import similarity_score

TITLE_MATCH_THRESHOLD = 0.35
TITLE_MARGIN = 0.10
SHORTLIST_MIN_SIMILARITY = 0.25
MAX_LLM_CANDIDATES = 6


@dataclass
class Attribution:
    """Either resolved (project_id set, with the method and a one-line why) or unresolved, in which
    case `candidates` is the shortlist the LLM step should choose from."""
    project_id: str | None = None
    method: str | None = None
    note: str = ""
    candidates: list[dict] = field(default_factory=list)


def _norm(value) -> str:
    return " ".join(str(value or "").lower().split())


def _attendee_emails(attendees: list[dict]) -> set[str]:
    return {_norm(a.get("email")) for a in attendees if a.get("email")}


def _attendee_names(attendees: list[dict]) -> set[str]:
    # A bare first name ("Sam") matches far too many people to count as evidence, so only
    # multi-word names are used.
    return {_norm(a.get("name")) for a in attendees if len(_norm(a.get("name")).split()) >= 2}


def _stakeholder_emails(stakeholder: dict) -> set[str]:
    """contact_info is free-form jsonb Intake fills from conversation, so there is no fixed key --
    any string value that looks like an email counts."""
    contact = stakeholder.get("contact_info") or {}
    return {_norm(v) for v in contact.values() if isinstance(v, str) and "@" in v}


def score_projects_by_attendees(attendees: list[dict], stakeholders_by_project: dict[str, list[dict]]) -> dict[str, int]:
    """Number of attendees who are known stakeholders of each project (matched by email, or by full
    name). Projects with no overlap are omitted."""
    emails, names = _attendee_emails(attendees), _attendee_names(attendees)
    scores: dict[str, int] = {}
    for project_id, stakeholders in stakeholders_by_project.items():
        matched = sum(
            1 for s in stakeholders
            if (_stakeholder_emails(s) & emails) or (_norm(s.get("name")) in names)
        )
        if matched:
            scores[project_id] = matched
    return scores


def _title_score(title: str, project: dict) -> float:
    """Best match against the project's own name or any human-confirmed alias (project_aliases,
    migration 057) -- teams rarely title a meeting with the project's exact name in Ondatrace."""
    names = [project.get("project_name") or ""] + list(project.get("aliases") or [])
    return max(similarity_score(title, name)["combined"] for name in names)


def rank_by_title(title: str, projects: list[dict], pool_ids: set[str] | None = None) -> list[tuple[dict, float]]:
    """projects may carry an "aliases" list; see _title_score."""
    ranked = [
        (p, _title_score(title, p))
        for p in projects if pool_ids is None or str(p["id"]) in pool_ids
    ]
    return sorted(ranked, key=lambda pair: pair[1], reverse=True)


def attribute_deterministically(
    title: str, attendees: list[dict], projects: list[dict], stakeholders_by_project: dict[str, list[dict]],
) -> Attribution:
    """projects: [{"id", "project_name"}]. Returns a resolved Attribution when the attendee list (and
    where needed, the title) settles it, else an unresolved one carrying the LLM shortlist."""
    scores = score_projects_by_attendees(attendees, stakeholders_by_project)

    if len(scores) == 1:
        (project_id, matched), = scores.items()
        return Attribution(
            project_id=project_id, method="attendees",
            note=f"{matched} attendee(s) are stakeholders of this project and of no other",
        )

    if len(scores) > 1:
        pool_ids = set(scores)
        ranked = rank_by_title(title, projects, pool_ids)
        top, top_score = ranked[0]
        runner_up = ranked[1][1] if len(ranked) > 1 else 0.0
        if top_score >= TITLE_MATCH_THRESHOLD and top_score - runner_up >= TITLE_MARGIN:
            return Attribution(
                project_id=str(top["id"]), method="title",
                note=f"attendees overlap {len(scores)} projects; the meeting title matches this one clearly best",
            )
        shortlist = [p for p, _ in ranked][:MAX_LLM_CANDIDATES]
        return Attribution(candidates=shortlist)

    # No attendee overlap with any project: title similarity is not enough to decide on its own, but
    # it does pick the shortlist worth spending an LLM call on.
    # (Character-level similarity is rarely exactly zero, so "some overlap" needs a floor.)
    ranked = [(p, s) for p, s in rank_by_title(title, projects) if s >= SHORTLIST_MIN_SIMILARITY]
    return Attribution(candidates=[p for p, _ in ranked][:MAX_LLM_CANDIDATES])
