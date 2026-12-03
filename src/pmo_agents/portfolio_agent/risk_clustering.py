"""Deterministic risk theming/dedup for top_risks_across_portfolio -- pure, no DB/LLM. Reuses the
shared pmo_agents.similarity module (promoted from backlog_ba this phase, now a third consumer)
directly on risk descriptions -- no title/description blending concern here since both sides are
the same kind of text.
"""

from __future__ import annotations

from pmo_agents.similarity import similarity_score

DEFAULT_THRESHOLDS = {"cluster_similarity_threshold": 0.5, "max_top_risks_groups": 10}

_SEVERITY_RANK = {"critical": 4, "high": 3, "medium": 2, "low": 1}


def _severity_rank(severity: str) -> int:
    return _SEVERITY_RANK.get(severity, 0)


def group_score(group: dict) -> int:
    """Shared ranking formula for a risk-group-shaped entry, whether it came from real
    risk_register clustering or a synthetic resource_conflict -- exposed so agent.py can re-sort
    the merged list with the same formula rather than duplicating it."""
    return _severity_rank(group["severity"]) * 10 + (group["project_count"] - 1) * 5


def _default_theme(members: list[dict]) -> str:
    if len(members) == 1:
        return members[0]["risk_description"]
    categories = {m.get("category") for m in members}
    category = next(iter(categories)) if len(categories) == 1 else "risk"
    return f"{len(members)} projects share a similar {category}: {members[0]['risk_description']}"


def cluster_portfolio_risks(
    open_risks_batch: dict[str, list[dict]], project_names: dict[str, str], config: dict | None = None
) -> list[dict]:
    """Flatten -> sort by severity desc (project_id/risk_key tie-break for determinism) ->
    greedy-group by pairwise similarity_score() on risk_description. group_key is deterministic
    (sorted member project_id:risk_key pairs), never random or order-dependent, so the model's
    narrow save tool can reference it reliably. theme gets a fully computed, never-blank fallback
    -- the only field an LLM may later overwrite."""
    cfg = {**DEFAULT_THRESHOLDS, **(config or {})}

    flat = []
    for project_id, risks in open_risks_batch.items():
        for r in risks:
            flat.append({**r, "project_id": project_id})

    flat.sort(key=lambda r: (-_severity_rank(r.get("severity")), r["project_id"], r.get("risk_key", "")))

    assigned: set[int] = set()
    groups: list[dict] = []
    for i, seed in enumerate(flat):
        if i in assigned:
            continue
        members_idx = [i]
        assigned.add(i)
        for j in range(i + 1, len(flat)):
            if j in assigned:
                continue
            candidate = flat[j]
            score = similarity_score(seed["risk_description"], candidate["risk_description"])
            if score["combined"] >= cfg["cluster_similarity_threshold"]:
                members_idx.append(j)
                assigned.add(j)

        members = [flat[k] for k in members_idx]
        member_ids = sorted(f"{m['project_id']}:{m.get('risk_key', '')}" for m in members)
        group_key = "riskgroup:" + ":".join(member_ids)
        categories = {m.get("category") for m in members}
        severities = [m.get("severity") for m in members]
        group_severity = max(severities, key=_severity_rank)

        groups.append(
            {
                "group_key": group_key,
                "severity": group_severity,
                "category": next(iter(categories)) if len(categories) == 1 else None,
                "projects": [
                    {
                        "project_id": m["project_id"],
                        "project_name": project_names.get(m["project_id"], m["project_id"]),
                        "risk_key": m.get("risk_key"),
                        "risk_description": m["risk_description"],
                    }
                    for m in members
                ],
                "project_count": len(members),
                "theme": _default_theme(members),
                "source": "risk_register",
            }
        )

    groups.sort(key=lambda g: -group_score(g))

    return groups[: cfg["max_top_risks_groups"]]
