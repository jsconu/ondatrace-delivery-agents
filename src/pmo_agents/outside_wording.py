"""What to say to people who may never have heard of Ondatrace: meeting invites and follow-up messages.

Says what needs discussing, in plain words. It leaves out the product and how it reached the finding, and any
sentence using product language is dropped rather than passed on."""
from __future__ import annotations

import re
from dataclasses import dataclass

from pmo_agents import mcp_finding_context

# Words that only make sense inside the product.
_INSIDE_WORDS = re.compile(r"ondatrace|\bscan|finding|source-backed|follow-through|\bimpact|evidence|signal|observ|detector|"
                           r"\bsources?\b|recheck|proposal", re.I)
_HEADLINE_PREFIX = re.compile(r"^(check decision follow-through|needs recheck|review the affected plan|check the missing \w+)\s*:\s*", re.I)


def _clean(text) -> str | None:
    """The text if an outsider would follow it, otherwise None."""
    text = (text or "").strip()
    return text if text and not _INSIDE_WORDS.search(text) else None


@dataclass(frozen=True)
class _Brief:
    topic: str              # what it's about, for a title or subject
    points: list[str]       # the facts, in order
    about_a_date: bool


def _brief(conn, org: str, detail: dict) -> _Brief:
    names = ", ".join(p["name"] for p in detail.get("projects") or [])
    impact = detail.get("diffusion")
    expected = mcp_finding_context.value_text(impact.get("expected_value")) if impact else None
    if impact and expected and names:
        decision = conn.execute("SELECT decision_text FROM decision_records WHERE id = %s AND org_id = %s",
                                (impact["decision_id"], org)).fetchone()
        agreed = _clean(decision["decision_text"]) if decision else None
        # A generic decision label is product metadata, not something a colleague
        # would naturally say. Keep a substantive agreed decision when available.
        is_generic = bool(agreed and re.fullmatch(
            r"(?:approved |accepted )?(?:project |task )?(?:target )?(?:completion )?date change",
            agreed.rstrip("."), re.I))
        points = [
            f"Hi, could you help me confirm the target date for {names}?",
            f"We currently have {expected} as the agreed completion date.",
            f"What we last agreed: {agreed.rstrip('.')}." if agreed and not is_generic else None,
        ]
        return _Brief(f"the date for {names}", [p for p in points if p], True)
    headline = _HEADLINE_PREFIX.sub("", detail["headline"]).strip()
    topic = _clean(headline) or (f"the plan for {names}" if names else "where this work stands")
    why = None if detail.get("currently_supported") is False else _clean(detail.get("why"))
    action = _clean(detail.get("action"))
    # A headline that starts with an instruction ("Check the date") reads as a thing to look at once the verb is
    # gone; a full sentence is quoted after the question instead. Recorded text keeps its own capitals, so a name
    # at the start ("Jira shows...") is never lowercased.
    subject_of = re.sub(r"^(?:check|review|discuss)\s+", "", topic, flags=re.I)
    opening = (f"Hi, could we take a quick look at {subject_of}?" if subject_of != topic
               else f"Hi, could we take a quick look at this? {topic.rstrip('.')}.")
    points = [
        opening,
        f"For context: {why}" if why else None,
        f"A possible next step: {action}" if action else None,
        f"This is for {names}." if names and names not in topic else None,
    ]
    return _Brief(topic, [p for p in points if p], False)


def meeting(conn, org: str, detail: dict) -> tuple[str, str]:
    """(title, body) for a calendar invite."""
    brief = _brief(conn, org, detail)
    closing = ("It would help to confirm whether that date still looks realistic and talk through any changes we may need."
               if brief.about_a_date else "It would be great to hear your perspective and agree on a practical next step.")
    return (f"Confirm {brief.topic}" if brief.about_a_date else f"Discuss: {brief.topic}"), "\n\n".join([*brief.points, closing])


def message(conn, org: str, detail: dict, *, asking_for_date: bool = False) -> dict:
    """{subject, body} for a follow-up email or chat message. asking_for_date: the point of it is to confirm a date."""
    brief = _brief(conn, org, detail)
    closing = ("Is that still looking realistic? If anything has changed, please let me know so we can adjust the plan."
               if brief.about_a_date else "Does that timing still look right to you? If not, what would you suggest we adjust?"
               if asking_for_date else "What are your thoughts? Happy to work through the next step together.")
    subject = (f"Quick date check: {brief.topic.removeprefix('the date for ')}" if brief.about_a_date
               else f"Quick date check: {brief.topic}" if asking_for_date else f"Quick question: {brief.topic}")
    return {"subject": subject[:200], "body": "\n\n".join([*brief.points, closing, "Thanks!"])}
