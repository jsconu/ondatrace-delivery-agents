from datetime import date, datetime

from pmo_agents.portfolio_agent.aggregation import (
    DEFAULT_THRESHOLDS,
    classify_project_staleness,
    compute_budget_rollup,
    compute_portfolio_health,
    compute_trend,
    rank_attention_needed,
    score_project_for_attention,
)

NOW = date(2026, 6, 15)


def test_classify_staleness_no_report_ever():
    bucket, meta = classify_project_staleness(None, NOW, DEFAULT_THRESHOLDS)
    assert bucket == "stale_no_recent_data"
    assert meta["reason"] == "no_status_report_ever"


def test_classify_staleness_old_report():
    row = {"overall_status": "on_track", "created_at": datetime(2026, 1, 1)}
    bucket, meta = classify_project_staleness(row, NOW, DEFAULT_THRESHOLDS)
    assert bucket == "stale_no_recent_data"
    assert meta["reason"] == "status_report_stale"


def test_classify_staleness_recent_report_passes_through_overall_status():
    row = {"overall_status": "at_risk", "created_at": datetime(2026, 6, 10)}
    bucket, meta = classify_project_staleness(row, NOW, DEFAULT_THRESHOLDS)
    assert bucket == "at_risk"
    assert meta["age_days"] == 5


def test_portfolio_health_counts_sum_to_total():
    buckets = {"p1": "on_track", "p2": "at_risk", "p3": "off_track", "p4": "on_track"}
    health = compute_portfolio_health(buckets)
    assert health["total_projects"] == 4
    assert sum(health[b]["count"] for b in ("on_track", "at_risk", "off_track", "insufficient_data", "stale_no_recent_data")) == 4
    assert health["on_track"]["count"] == 2
    assert health["at_risk"]["count"] == 1
    assert health["off_track"]["count"] == 1


def test_portfolio_health_all_buckets_present_even_if_zero():
    health = compute_portfolio_health({"p1": "on_track"})
    assert set(["on_track", "at_risk", "off_track", "insufficient_data", "stale_no_recent_data"]) <= set(health.keys())
    assert health["off_track"]["count"] == 0


def test_score_project_for_attention_reasons_are_specific_not_generic():
    score, reasons = score_project_for_attention(
        "off_track", {}, [{"severity": "high"}, {"severity": "high"}], DEFAULT_THRESHOLDS
    )
    assert any("off_track" in r for r in reasons)
    assert any("2 open high-severity" in r for r in reasons)
    assert score == 30 + 8 * 2


def test_score_project_for_attention_stale_reason_names_the_specific_gap():
    score, reasons = score_project_for_attention(
        "stale_no_recent_data", {"reason": "no_status_report_ever"}, [], DEFAULT_THRESHOLDS
    )
    assert any("no status report has ever been run" in r for r in reasons)


def test_score_project_for_attention_issues_get_their_own_reason_line():
    score, reasons = score_project_for_attention(
        "on_track", {}, [], DEFAULT_THRESHOLDS, open_issues=[{"severity": "high"}, {"severity": "medium"}]
    )
    assert any("open high-severity issue" in r for r in reasons)
    assert any("open medium-severity issue" in r for r in reasons)
    assert not any("risk(s)" in r for r in reasons)  # never blended with the risk wording
    assert score == 0 + 8 * 1 + 3 * 1


def test_score_project_for_attention_defaults_to_no_issues():
    # every existing 4-positional-arg call site keeps working unchanged.
    score, reasons = score_project_for_attention("on_track", {}, [], DEFAULT_THRESHOLDS)
    assert score == 0
    assert reasons == []


def test_rank_attention_needed_config_change_reorders_projects_via_issue_weight():
    config_low = {**DEFAULT_THRESHOLDS, "high_severity_issue_weight": 1}
    config_high = {**DEFAULT_THRESHOLDS, "high_severity_issue_weight": 20}

    def scores(config):
        s1 = score_project_for_attention("off_track", {}, [], config)
        s2 = score_project_for_attention("on_track", {}, [], config, open_issues=[{"severity": "high"}] * 3)
        return {"p1": s1, "p2": s2}

    ranked_low = rank_attention_needed(scores(config_low), {"p1": "P1", "p2": "P2"}, config_low)
    ranked_high = rank_attention_needed(scores(config_high), {"p1": "P1", "p2": "P2"}, config_high)

    assert [r["project_id"] for r in ranked_low] == ["p1", "p2"]
    assert [r["project_id"] for r in ranked_high] == ["p2", "p1"]


def test_rank_attention_needed_orders_by_score_desc():
    scores = {"p1": (10.0, ["a"]), "p2": (30.0, ["b"]), "p3": (20.0, ["c"])}
    ranked = rank_attention_needed(scores, {"p1": "P1", "p2": "P2", "p3": "P3"}, DEFAULT_THRESHOLDS)
    assert [r["project_id"] for r in ranked] == ["p2", "p3", "p1"]


def test_rank_attention_needed_config_change_reorders_projects():
    # p1 is off_track with no risks; p2 is on_track with 3 high-severity risks
    config_low_risk_weight = {**DEFAULT_THRESHOLDS, "high_severity_risk_weight": 1}
    config_high_risk_weight = {**DEFAULT_THRESHOLDS, "high_severity_risk_weight": 20}

    def scores(config):
        s1 = score_project_for_attention("off_track", {}, [], config)
        s2 = score_project_for_attention("on_track", {}, [{"severity": "high"}] * 3, config)
        return {"p1": s1, "p2": s2}

    ranked_low = rank_attention_needed(scores(config_low_risk_weight), {"p1": "P1", "p2": "P2"}, config_low_risk_weight)
    ranked_high = rank_attention_needed(scores(config_high_risk_weight), {"p1": "P1", "p2": "P2"}, config_high_risk_weight)

    assert [r["project_id"] for r in ranked_low] == ["p1", "p2"]
    assert [r["project_id"] for r in ranked_high] == ["p2", "p1"]


def test_budget_rollup_unavailable_when_no_data_anywhere():
    rollup = compute_budget_rollup({}, {"p1": None}, {"p1": "Project One"})
    assert rollup["available"] is False


def test_budget_rollup_available_with_budget_amount_only():
    rollup = compute_budget_rollup(
        {}, {"p1": 10000}, {"p1": "Project One"},
    )
    assert rollup["available"] is True
    row = rollup["projects"][0]
    assert row["project_id"] == "p1"
    assert row["budget_amount"] == 10000
    assert row["total_spend"] == 0.0
    assert row["status"] == "under_budget"
    assert row["pct_used"] == 0.0


def test_budget_rollup_available_with_spend_only_no_target():
    rollup = compute_budget_rollup(
        {"p1": {"total_spend": 5000}}, {"p1": None}, {"p1": "Project One"},
    )
    assert rollup["available"] is True
    row = rollup["projects"][0]
    assert row["status"] == "no_target"
    assert row["pct_used"] is None
    assert rollup["total_budget"] is None
    assert rollup["total_spend"] == 5000


def test_budget_rollup_flags_over_budget_project():
    rollup = compute_budget_rollup(
        {"p1": {"total_spend": 12000}}, {"p1": 10000}, {"p1": "Project One"},
    )
    row = rollup["projects"][0]
    assert row["status"] == "over_budget"
    assert row["pct_used"] == 1.2


def test_budget_rollup_totals_sum_across_projects():
    spend_batch = {"p1": {"total_spend": 3000}, "p2": {"total_spend": 1000}}
    budget_amounts = {"p1": 5000, "p2": None}
    project_names = {"p1": "Project One", "p2": "Project Two"}

    rollup = compute_budget_rollup(spend_batch, budget_amounts, project_names)
    assert rollup["total_budget"] == 5000
    assert rollup["total_spend"] == 4000
    assert len(rollup["projects"]) == 2


def test_trend_baseline_when_no_prior_report():
    health = compute_portfolio_health({"p1": "on_track"})
    assert compute_trend(health, None, DEFAULT_THRESHOLDS) == "baseline"


def test_trend_improving_when_health_gets_better():
    prior_health = compute_portfolio_health({"p1": "off_track", "p2": "off_track"})
    current_health = compute_portfolio_health({"p1": "on_track", "p2": "on_track"})
    trend = compute_trend(current_health, {"portfolio_health": prior_health}, DEFAULT_THRESHOLDS)
    assert trend == "improving"


def test_trend_degrading_when_health_gets_worse():
    prior_health = compute_portfolio_health({"p1": "on_track", "p2": "on_track"})
    current_health = compute_portfolio_health({"p1": "off_track", "p2": "off_track"})
    trend = compute_trend(current_health, {"portfolio_health": prior_health}, DEFAULT_THRESHOLDS)
    assert trend == "degrading"


def test_trend_flat_within_epsilon():
    # A custom config with a small at_risk weight so one project's change falls within epsilon --
    # none of the default weights (0/10/15/20/30) differ by less than epsilon on their own, so a
    # meaningful "flat" case needs a config where the actual score delta is small but nonzero.
    small_delta_config = {**DEFAULT_THRESHOLDS, "severity_weights": {**DEFAULT_THRESHOLDS["severity_weights"], "at_risk": 3}}
    prior_health = compute_portfolio_health({"p1": "on_track", "p2": "on_track", "p3": "on_track"})
    current_health = compute_portfolio_health({"p1": "on_track", "p2": "on_track", "p3": "at_risk"})
    trend = compute_trend(current_health, {"portfolio_health": prior_health}, small_delta_config)
    assert trend == "flat"
