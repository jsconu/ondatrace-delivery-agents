"""Signal-quality primitives shared by connector and agent layers."""

from __future__ import annotations

from datetime import datetime, timezone


DEFAULT_RELIABILITY = {
    "jira": 0.90,
    "asana": 0.90,
    "monday": 0.90,
    "smartsheet": 0.90,
    "kantata": 0.90,
    "slack": 0.70,
    "teams": 0.70,
    "gmail_email": 0.75,
    "outlook_email": 0.75,
    "meeting_transcript": 0.65,
    "calendar": 0.85,
    "manual": 0.80,
}


def default_source_reliability(source: str) -> float:
    normalized = (source or "").lower()
    for key, score in DEFAULT_RELIABILITY.items():
        if key in normalized:
            return score
    return 0.70


def freshness_score(observed_at: datetime | None, expires_at: datetime | None, now: datetime | None = None) -> float:
    """Simple deterministic freshness score: current=1, expired=0, linearly decays in between."""
    now = now or datetime.now(timezone.utc)
    if expires_at is None:
        return 1.0
    if observed_at is None or expires_at <= observed_at:
        return 0.0 if now >= expires_at else 1.0
    if now <= observed_at:
        return 1.0
    if now >= expires_at:
        return 0.0
    total = (expires_at - observed_at).total_seconds()
    remaining = (expires_at - now).total_seconds()
    return max(0.0, min(1.0, remaining / total))


def effective_signal_confidence(source_reliability: float, freshness: float, inference_confidence: float = 1.0) -> float:
    return max(0.0, min(1.0, source_reliability * freshness * inference_confidence))
