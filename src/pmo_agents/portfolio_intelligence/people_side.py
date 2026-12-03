"""The people side of an attention item: change management, training and enablement.

Every suggested next step on Today carries it, so it isn't left as a separate workstream someone
remembers later. These lines are inference -- what usually has to happen for people when this kind
of change lands -- and are labelled that way wherever they're shown. The agents that write
suggested actions add their own evidence-based people side through the shared agent contract.
"""

from __future__ import annotations

INFERENCE = "inference"


def _names(item: dict) -> list[str]:
    return [p["name"] for p in item.get("projects") or [] if p.get("name")]


def people_side(item: dict) -> list[tuple[str, str]]:
    """(text, basis) lines for a Today queue item or detail. Basis is always 'inference' here."""
    kind = item.get("kind")
    names = _names(item)
    lines: list[str] = []
    if kind == "contradiction":
        lines = [
            "Before it's settled, find who has already acted on either value, such as customer emails, "
            "launch plans or training dates. They'll need the confirmed one from one owner.",
            "Once it's confirmed, say why it changed so teams stop using the old value.",
        ]
    elif kind == "cross_project_impact":
        target = names[-1] if names else "the affected project"
        lines = [
            f"Tell the {target} team, and anyone planning around it such as support, sales or training, "
            "before dates move rather than after.",
            "If scope or timing changes, update the plans, guides and training people work from.",
        ]
    elif kind == "proposed_change":
        proposal = item.get("proposal") or {}
        field = (proposal.get("field_name") or "").lower()
        target = proposal.get("target_type")
        if "date" in field:
            lines = ["People planning around the current date need the new one and the reason, from the project owner."]
        elif field == "create" and target in ("risk", "issue"):
            lines = [f"Name who this {target} would affect and how they'd hear about it if it lands."]
        elif field == "create":
            lines = ["Make sure the owner knows this is theirs and has what they need to do it."]
        else:
            lines = ["Say who this change affects and how they'll find out."]
    elif kind == "decision_needed":
        lines = ["Once it's decided, tell the affected teams why as well as what, and update the materials they work from."]
    elif kind == "decision_outcome":
        lines = ["Share what happened with the people the decision affected, including anything that changes for them."]
    return [(line, INFERENCE) for line in lines]
