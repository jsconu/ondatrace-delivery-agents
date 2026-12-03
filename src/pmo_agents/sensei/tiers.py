"""Sensei tip tiers, driven by the user's own gamification points_level (compute_user_level) --
reuses the existing points ledger as the "how familiar is this person with the app" signal instead
of inventing a second tracker. Novice/practitioner/expert map onto the same LEVEL_THRESHOLDS a
user is already progressing through on the Ranking page, so a tip's complexity rises in step with
real accumulated usage."""

from __future__ import annotations

TIER_NAMES = ["novice", "practitioner", "expert"]


def tier_for_points_level(points_level: int) -> str:
    if points_level <= 1:
        return "novice"
    if points_level <= 3:
        return "practitioner"
    return "expert"
