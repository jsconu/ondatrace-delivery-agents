from datetime import datetime, timedelta, timezone

from pmo_agents.signal_quality import (
    default_source_reliability,
    effective_signal_confidence,
    freshness_score,
)


def test_known_sources_get_different_default_reliability():
    assert default_source_reliability("jira") > default_source_reliability("slack")
    assert default_source_reliability("gmail_email") > default_source_reliability("meeting_transcript")


def test_freshness_decays_between_observed_and_expiry():
    observed = datetime(2026, 9, 25, 12, tzinfo=timezone.utc)
    expires = observed + timedelta(hours=10)
    halfway = observed + timedelta(hours=5)
    assert freshness_score(observed, expires, halfway) == 0.5


def test_effective_confidence_combines_source_freshness_and_inference():
    score = effective_signal_confidence(0.8, 0.5, 0.75)
    assert round(score, 3) == 0.3
