"""Pinned-preserving grooming resequencing — pure, no DB. A pinned item's rank must never be
silently changed by a grooming run; unpinned items are re-ranked by score around the pinned ones.
"""

from __future__ import annotations

from pmo_agents.backlog_ba.scoring import score_priority


def resequence(items: list[dict], config: dict) -> list[dict]:
    """items: [{"id", "priority_inputs" (a dict with a "raw" key holding the raw scoring
    dimensions, or the raw dimensions directly for a never-scored item), "pinned_override",
    "priority_rank" (current, possibly None), "stale_cycle_count", "created_at"}, ...] — for one
    project's non-done items. Returns the same items with priority_score, priority_inputs,
    priority_rank, priority_rank_previous, stale_cycle_count, and rank_delta recomputed.

    Pinned items with an existing rank keep that EXACT rank number, unconditionally. Unpinned
    items fill the remaining rank slots in score order. A pinned item with no prior rank yet
    (freshly pinned before ever being ranked) competes normally for a slot in this one pass —
    whichever slot it lands in becomes the "existing rank position" all future runs hold fixed.
    """
    scored = []
    for item in items:
        # customer_facing is always sourced from the item's own column, never from priority_inputs
        # (which could otherwise go stale relative to the real column after a later
        # create_or_update_item update).
        raw = {
            **item["priority_inputs"].get("raw", item["priority_inputs"]),
            "customer_facing": item.get("customer_facing", False),
        }
        score, computed = score_priority(raw, config)
        scored.append(
            {
                **item,
                "priority_score": score,
                "priority_inputs": {"raw": raw, **computed},
                "priority_rank_previous": item.get("priority_rank"),
            }
        )

    pinned = [i for i in scored if i["pinned_override"] and i["priority_rank_previous"] is not None]
    unpinned = [
        i for i in scored if not (i["pinned_override"] and i["priority_rank_previous"] is not None)
    ]

    occupied = {i["priority_rank_previous"] for i in pinned}
    for i in pinned:
        i["priority_rank"] = i["priority_rank_previous"]

    free_ranks = sorted(r for r in range(1, len(scored) + 1) if r not in occupied)
    unpinned_sorted = sorted(
        unpinned, key=lambda i: (-i["priority_score"], i["created_at"], i["id"])
    )
    for item, rank in zip(unpinned_sorted, free_ranks):
        item["priority_rank"] = rank

    for item in scored:
        prev, new = item["priority_rank_previous"], item["priority_rank"]
        item["rank_delta"] = (prev - new) if prev is not None else 0
        moved = prev is not None and new == prev
        item["stale_cycle_count"] = (item.get("stale_cycle_count", 0) + 1) if moved else 0

    return scored
