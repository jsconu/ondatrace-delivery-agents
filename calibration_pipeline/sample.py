"""Deterministic stratified sampling -- no RNG anywhere, so "deterministic" is true by
construction, not by seeding. Buckets issues by three derived dimensions (reopen count, dependency
chain depth, tech-debt language density) into low/medium/high terciles, groups into strata, and
allocates the target sample size across strata so rare-but-important combinations (e.g.
high-reopen + deep-dependency + high-techdebt) are never dropped just because they're a small
slice of the population.
"""

from __future__ import annotations

import statistics
from collections import deque
from typing import Callable


def compute_dependency_depth(issue: dict, by_id: dict) -> int:
    """BFS over linked_issues -- longest reachable chain, visited-set cycle guard, same shape as
    risk_agent.rubric's own dependency-chain BFS."""
    start = issue["issue_id"]
    visited = {start}
    queue = deque([(start, 0)])
    max_depth = 0
    while queue:
        current_id, depth = queue.popleft()
        max_depth = max(max_depth, depth)
        current = by_id.get(current_id)
        if current is None:
            continue
        for linked_id in current.get("linked_issues", []):
            if linked_id not in visited:
                visited.add(linked_id)
                queue.append((linked_id, depth + 1))
    return max_depth


def compute_techdebt_density(issue: dict, phrases: list[str]) -> float:
    comments = issue.get("comments", [])
    if not comments or not phrases:
        return 0.0
    hits = 0
    for c in comments:
        text = (c.get("text") or "").lower()
        hits += sum(1 for p in phrases if p in text)
    return hits / len(comments)


def _bucket_map(values: list[float]) -> dict[float, str]:
    """Tercile cut points over the given population. Degenerate populations (fewer than 3 distinct
    values) collapse to a single bucket rather than raising -- there's nothing meaningful to
    tercile-split."""
    distinct = sorted(set(values))
    if len(distinct) < 3:
        return {v: "all" for v in distinct}
    cut_low, cut_high = statistics.quantiles(values, n=3)
    result = {}
    for v in distinct:
        if v <= cut_low:
            result[v] = "low"
        elif v <= cut_high:
            result[v] = "medium"
        else:
            result[v] = "high"
    return result


def sample_fixture(
    issues: list[dict], target_size: int, techdebt_phrases: list[str] | None = None,
) -> list[dict]:
    if target_size >= len(issues):
        return sorted(issues, key=lambda i: i["issue_id"])

    phrases = techdebt_phrases or []
    by_id = {i["issue_id"]: i for i in issues}

    reopen_values = [i.get("reopened_count", 0) for i in issues]
    depth_values = [compute_dependency_depth(i, by_id) for i in issues]
    techdebt_values = [compute_techdebt_density(i, phrases) for i in issues]

    reopen_buckets = _bucket_map(reopen_values)
    depth_buckets = _bucket_map(depth_values)
    techdebt_buckets = _bucket_map(techdebt_values)

    strata: dict[tuple, list[dict]] = {}
    for issue, rv, dv, tv in zip(issues, reopen_values, depth_values, techdebt_values):
        key = (reopen_buckets[rv], depth_buckets[dv], techdebt_buckets[tv])
        strata.setdefault(key, []).append(issue)

    # Deterministic stratum ordering by stratum-key string, not insertion/list order.
    sorted_keys = sorted(strata.keys(), key=str)
    for key in sorted_keys:
        strata[key].sort(key=lambda i: i["issue_id"])

    # Floor of 1 per non-empty stratum first -- never drop a rare-but-important combination.
    allocation = {key: 1 for key in sorted_keys}
    remaining = target_size - len(sorted_keys)

    if remaining > 0:
        capacities = {key: len(strata[key]) - allocation[key] for key in sorted_keys}
        total_capacity = sum(capacities.values())
        if total_capacity > 0:
            raw_shares = {key: remaining * capacities[key] / total_capacity for key in sorted_keys}
            floor_shares = {key: min(int(raw_shares[key]), capacities[key]) for key in sorted_keys}
            for key in sorted_keys:
                allocation[key] += floor_shares[key]
            leftover = remaining - sum(floor_shares.values())
            # Largest-remainder method: distribute leftover by fractional remainder, tie-broken by
            # stratum key string for full determinism.
            remainder_order = sorted(
                sorted_keys, key=lambda key: (-(raw_shares[key] - floor_shares[key]), key)
            )
            for key in remainder_order:
                if leftover <= 0:
                    break
                if allocation[key] < len(strata[key]):
                    allocation[key] += 1
                    leftover -= 1
    elif remaining < 0:
        # target_size is smaller than the number of non-empty strata -- can't even give everyone
        # their floor of 1. Trim deterministically from the strata sorted last (arbitrary but
        # stable), rather than raising: a smaller-than-ideal sample is still a valid sample.
        for key in reversed(sorted_keys):
            if remaining >= 0:
                break
            allocation[key] = 0
            remaining += 1

    result = []
    for key in sorted_keys:
        members = strata[key]
        count = min(allocation[key], len(members))
        if count <= 0:
            continue
        if count >= len(members):
            result.extend(members)
        else:
            # Evenly-spaced systematic pick within the stratum -- strictly increasing indices
            # since step = len(members) / count >= 1 whenever count <= len(members).
            step = len(members) / count
            picked = [min(int(i * step), len(members) - 1) for i in range(count)]
            result.extend(members[i] for i in picked)

    return sorted(result, key=lambda i: i["issue_id"])
