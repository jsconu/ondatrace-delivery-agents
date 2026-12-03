"""A few plain sentences that put a finding in context for the person reading it in the card: what kind of
check it is, the decision it follows up, what was expected and what the sources last showed, why it needs a
recheck, when it was seen, and what it rests on. Built only from the already access-checked detail
(AttentionView.item) and the org's own decision record, so it shows nothing the detail doesn't."""
from __future__ import annotations

from datetime import date, datetime

from pmo_agents.portfolio_intelligence.attention import ATTENTION_KIND_LABELS

_MAX_SOURCES = 3


def _day(value) -> str | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if isinstance(value, datetime | date):
        return f"{value:%b} {value.day}, {value.year}"
    return None


def value_text(value) -> str | None:
    if isinstance(value, dict):
        value = value.get("value", value.get("date"))
    if value is None or value == "" or isinstance(value, dict | list):
        return None
    return _day(value) if isinstance(value, str) and len(value) == 10 and value[4] == "-" else str(value)


def lines(conn, org_id: str, detail: dict, *, timing: bool = True) -> list[str]:
    """timing=False leaves out first/last seen, for pages that already show those dates."""
    out = []
    kind = ATTENTION_KIND_LABELS.get(detail.get("kind"))
    projects = [p["name"] for p in detail.get("projects") or []]
    if kind:
        out.append(f"{kind}" + (f" for {', '.join(projects)}." if projects else "."))
    impact = detail.get("diffusion")
    if impact:
        decision = conn.execute("SELECT decision_text, actor, decided_at FROM decision_records WHERE id = %s AND org_id = %s",
                                (impact["decision_id"], org_id)).fetchone()
        if decision:
            who = " by " + decision["actor"] if decision["actor"] else ""
            when = " on " + _day(decision["decided_at"]) if _day(decision["decided_at"]) else ""
            out.append(f"The decision{who}{when}: {decision['decision_text'].rstrip('.')}.")
        expected, observed = value_text(impact.get("expected_value")), value_text(impact.get("observed_value"))
        if expected:
            out.append(f"Ondatrace checks that {impact['label']} shows {expected}."
                       + (f" The last reading showed {observed}." if observed else ""))
    if detail.get("currently_supported") is False:
        out.append("Why it needs a recheck: the latest scan of the sources didn't find this again. The source may "
                   "have changed, or it wasn't part of that scan. Open the source to confirm before you act.")
    first, last = _day(detail.get("first_observed_at")), _day(detail.get("last_observed_at"))
    if first and timing:
        out.append(f"First noticed {first}" + (f", last seen {last}." if last and last != first else "."))
    evidence = detail.get("evidence") or []
    if evidence:
        named = []
        for e in evidence[:_MAX_SOURCES]:
            author = e.get("author")
            # "saved by Claude" (source_marks.saved_by) reads after a comma, not after "from".
            joiner = ", " if author and author.startswith("saved by ") else " from "
            label = joiner.join(filter(None, [e.get("source_label"), author]))
            when = _day(e.get("occurred_at"))
            named.append(label + (f" ({when})" if when else "") if label else None)
        named = [n for n in named if n]
        more = len(evidence) - len(named)
        count = f"{len(evidence)} source" + ("s" if len(evidence) != 1 else "")
        out.append(f"Based on {count}" + (": " + "; ".join(named) + (f"; and {more} more" if more > 0 else "") if named else "") + ".")
    else:
        out.append("No source passage is attached to this finding.")
    return out
