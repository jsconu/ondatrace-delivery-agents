from datetime import date, datetime, timedelta

from pmo_agents.status_agent.rubric import classify_status

NOW = date(2026, 6, 15)


def _task(id="t1", title="Task", status="in_progress", due_date=None, planned_start_date=None,
          created_at=None, updated_at=None):
    return {
        "id": id, "title": title, "status": status, "due_date": due_date,
        "planned_start_date": planned_start_date,
        "created_at": created_at or datetime(2026, 5, 1),
        "updated_at": updated_at or datetime(2026, 5, 1),
    }


def _milestone(id="m1", name="Milestone", target_date=None, owner="Jane", status="planned"):
    return {"id": id, "name": name, "target_date": target_date, "owner": owner, "status": status}


def test_overdue_milestone_classifies_off_track_and_cites_it():
    milestones = [_milestone(name="Launch", target_date=date(2026, 6, 1), status="planned")]
    tasks = [_task(updated_at=datetime(2026, 6, 10))]
    result = classify_status(tasks, milestones, {}, blockers=[], now=NOW)
    assert result.overall_status == "off_track"
    assert any("Launch" in c and "2026-06-01" in c for c in result.status_citations)


def test_milestone_slip_within_grace_period_is_at_risk_not_off_track():
    # NOW - target_date = 5 days, well under the 10-day default grace window -- this must be
    # at_risk, not off_track, and the citation should name the slip and the grace window.
    milestones = [_milestone(name="Launch", target_date=date(2026, 6, 10), status="planned")]
    tasks = [_task(updated_at=datetime(2026, 6, 10))]
    result = classify_status(tasks, milestones, {}, blockers=[], now=NOW)
    assert result.overall_status == "at_risk"
    assert any("Launch" in c and "slipped 5 day" in c for c in result.status_citations)


def test_milestone_slip_beyond_grace_period_is_off_track():
    # 14 days late, same shape as test_overdue_milestone_classifies_off_track_and_cites_it --
    # confirms the grace-period change genuinely preserves off_track once slip exceeds the window,
    # not just coincidentally.
    milestones = [_milestone(name="Launch", target_date=date(2026, 6, 1), status="planned")]
    tasks = [_task(updated_at=datetime(2026, 6, 10))]
    result = classify_status(tasks, milestones, {}, blockers=[], now=NOW)
    assert result.overall_status == "off_track"


def test_unassigned_milestone_owner_is_at_risk():
    milestones = [_milestone(owner=None, target_date=date(2026, 12, 1))]
    tasks = [_task(updated_at=datetime(2026, 6, 10))]
    result = classify_status(tasks, milestones, {}, blockers=[], now=NOW)
    assert result.overall_status == "at_risk"
    assert any("no assigned owner" in c for c in result.status_citations)


def test_stale_due_tasks_percentage_triggers_at_risk():
    tasks = [
        _task(id="t1", due_date=date(2026, 6, 10), updated_at=datetime(2026, 5, 1)),
        _task(id="t2", due_date=date(2026, 6, 12), updated_at=datetime(2026, 5, 1)),
        _task(id="t3", due_date=date(2026, 6, 5), updated_at=datetime(2026, 6, 14)),
    ]
    result = classify_status(tasks, [], {}, blockers=[], now=NOW)
    assert result.overall_status == "at_risk"
    assert any("tasks due in the last" in c for c in result.status_citations)


def test_old_blocker_triggers_at_risk():
    tasks = [_task(updated_at=datetime(2026, 6, 10))]
    blockers = [{"item_type": "task", "item_id": "t9", "title": "Blocked thing",
                 "owner": None, "first_seen_at": date(2026, 6, 1), "age_days": 14}]
    result = classify_status(tasks, [], {}, blockers=blockers, now=NOW)
    assert result.overall_status == "at_risk"
    assert any("blocked for 14 days" in c for c in result.status_citations)


def test_recent_blocker_does_not_trigger_at_risk():
    tasks = [_task(updated_at=datetime(2026, 6, 10))]
    blockers = [{"item_type": "task", "item_id": "t9", "title": "Blocked thing",
                 "owner": None, "first_seen_at": date(2026, 6, 14), "age_days": 1}]
    result = classify_status(tasks, [], {}, blockers=blockers, now=NOW)
    assert result.overall_status == "on_track"


def test_late_start_task_triggers_at_risk():
    tasks = [_task(status="not_started", planned_start_date=date(2026, 6, 1),
                    updated_at=datetime(2026, 5, 1))]
    result = classify_status(tasks, [], {}, blockers=[], now=NOW)
    assert result.overall_status == "at_risk"
    assert any("planned to start 2026-06-01" in c for c in result.status_citations)


def test_future_planned_start_date_excluded_from_stale_and_at_risk():
    # a task with a future planned_start_date and no updates yet is legitimately "not yet started,
    # as planned" -- it must not count as stale, at_risk, or against the update-coverage check.
    # A second, currently-active task with recent activity provides real assessable signal so the
    # project overall reaches on_track rather than insufficient_data (a project with ONLY
    # not-yet-due work has no assessable signal at all, which is correctly insufficient_data, not
    # what this test is checking).
    tasks = [
        _task(id="future", status="not_started", planned_start_date=date(2026, 7, 1),
              updated_at=datetime(2026, 1, 1)),
        _task(id="active", updated_at=datetime(2026, 6, 10)),
    ]
    result = classify_status(tasks, [], {}, blockers=[], now=NOW)
    assert result.overall_status == "on_track"
    assert result.stale_items == []
    assert not any("planned to start" in c for c in result.status_citations)


def test_project_with_only_not_yet_due_work_is_insufficient_data():
    tasks = [_task(status="not_started", planned_start_date=date(2026, 7, 1),
                    updated_at=datetime(2026, 1, 1))]
    result = classify_status(tasks, [], {}, blockers=[], now=NOW)
    assert result.overall_status == "insufficient_data"


def test_zero_active_tasks_is_insufficient_data_not_on_track():
    result = classify_status([], [], {}, blockers=[], now=NOW)
    assert result.overall_status == "insufficient_data"
    assert result.confidence == "low"


def test_low_update_coverage_is_insufficient_data_not_on_track():
    tasks = [_task(id=f"t{i}", updated_at=datetime(2020, 1, 1), created_at=datetime(2020, 1, 1))
             for i in range(5)]
    result = classify_status(tasks, [], {}, blockers=[], now=NOW)
    assert result.overall_status == "insufficient_data"
    assert result.confidence == "low"


def test_sparse_data_and_firing_at_risk_trigger_together_at_risk_wins():
    # 5 tasks with old activity (would trigger insufficient_data on its own) PLUS an unassigned
    # milestone (a real at_risk trigger) -- at_risk must win, concrete evidence beats sparse-data.
    tasks = [_task(id=f"t{i}", updated_at=datetime(2020, 1, 1), created_at=datetime(2020, 1, 1))
             for i in range(5)]
    milestones = [_milestone(owner=None, target_date=date(2026, 12, 1))]
    result = classify_status(tasks, milestones, {}, blockers=[], now=NOW)
    assert result.overall_status == "at_risk"


def test_on_track_when_no_triggers_fire():
    tasks = [_task(updated_at=datetime(2026, 6, 10))]
    result = classify_status(tasks, [], {}, blockers=[], now=NOW)
    assert result.overall_status == "on_track"
    assert result.confidence == "normal"


def test_config_change_flips_classification():
    tasks = [
        _task(id="t1", due_date=date(2026, 6, 10), updated_at=datetime(2026, 5, 1)),
        _task(id="t2", due_date=date(2026, 6, 12), updated_at=datetime(2026, 5, 1)),
        _task(id="t3", due_date=date(2026, 6, 5), updated_at=datetime(2026, 6, 14)),
    ]
    lenient = classify_status(tasks, [], {}, blockers=[], now=NOW, config={"at_risk_stale_pct": 0.9})
    strict = classify_status(tasks, [], {}, blockers=[], now=NOW, config={"at_risk_stale_pct": 0.1})
    assert lenient.overall_status == "on_track"
    assert strict.overall_status == "at_risk"


def test_stale_items_lists_tasks_with_no_recent_activity():
    tasks = [
        _task(id="t1", updated_at=datetime(2026, 1, 1), created_at=datetime(2026, 1, 1)),
        _task(id="t2", updated_at=datetime(2026, 6, 14), created_at=datetime(2026, 1, 1)),
    ]
    result = classify_status(tasks, [], {}, blockers=[], now=NOW)
    stale_ids = [i["item_id"] for i in result.stale_items]
    assert "t1" in stale_ids
    assert "t2" not in stale_ids


def test_budget_overrun_beyond_threshold_classifies_off_track_and_cites_figures():
    tasks = [_task(updated_at=datetime(2026, 6, 10))]
    budget_signal = {"budget_amount": 10000.0, "total_spend": 12000.0, "overrun_pct": 20.0}
    result = classify_status(tasks, [], {}, blockers=[], now=NOW, budget_signal=budget_signal)
    assert result.overall_status == "off_track"
    assert any("Budget burn rate" in c and "12000.00" in c and "10000.00" in c for c in result.status_citations)


def test_budget_overrun_within_threshold_does_not_trigger_off_track():
    tasks = [_task(updated_at=datetime(2026, 6, 10))]
    budget_signal = {"budget_amount": 10000.0, "total_spend": 10500.0, "overrun_pct": 5.0}
    result = classify_status(tasks, [], {}, blockers=[], now=NOW, budget_signal=budget_signal)
    assert result.overall_status == "on_track"


def test_no_budget_signal_never_guessed():
    tasks = [_task(updated_at=datetime(2026, 6, 10))]
    result = classify_status(tasks, [], {}, blockers=[], now=NOW, budget_signal=None)
    assert result.overall_status == "on_track"
    assert not any("Budget" in c for c in result.status_citations)


def test_metric_off_target_higher_is_better_triggers_at_risk():
    tasks = [_task(updated_at=datetime(2026, 6, 10))]
    metric_signals = [{
        "metric_name": "Sprint velocity", "target_value": 40.0, "latest_value": 30.0,
        "direction": "higher_is_better", "shortfall_pct": 25.0,
    }]
    result = classify_status(tasks, [], {}, blockers=[], now=NOW, metric_signals=metric_signals)
    assert result.overall_status == "at_risk"
    assert any("Sprint velocity" in c and "25.0%" in c for c in result.status_citations)


def test_metric_off_target_lower_is_better_triggers_at_risk():
    tasks = [_task(updated_at=datetime(2026, 6, 10))]
    metric_signals = [{
        "metric_name": "Defect rate", "target_value": 5.0, "latest_value": 8.0,
        "direction": "lower_is_better", "shortfall_pct": 60.0,
    }]
    result = classify_status(tasks, [], {}, blockers=[], now=NOW, metric_signals=metric_signals)
    assert result.overall_status == "at_risk"
    assert any("Defect rate" in c for c in result.status_citations)


def test_metric_within_threshold_does_not_trigger():
    tasks = [_task(updated_at=datetime(2026, 6, 10))]
    metric_signals = [{
        "metric_name": "Sprint velocity", "target_value": 40.0, "latest_value": 38.0,
        "direction": "higher_is_better", "shortfall_pct": 5.0,
    }]
    result = classify_status(tasks, [], {}, blockers=[], now=NOW, metric_signals=metric_signals)
    assert result.overall_status == "on_track"


def test_no_metric_signals_never_guessed():
    tasks = [_task(updated_at=datetime(2026, 6, 10))]
    result = classify_status(tasks, [], {}, blockers=[], now=NOW, metric_signals=None)
    assert result.overall_status == "on_track"
    assert not any("Metric" in c for c in result.status_citations)


def test_metric_off_target_threshold_config_override():
    tasks = [_task(updated_at=datetime(2026, 6, 10))]
    metric_signals = [{
        "metric_name": "Sprint velocity", "target_value": 40.0, "latest_value": 38.0,
        "direction": "higher_is_better", "shortfall_pct": 5.0,
    }]
    lenient = classify_status(
        tasks, [], {}, blockers=[], now=NOW, metric_signals=metric_signals,
        config={"metric_off_target_pct": 20},
    )
    strict = classify_status(
        tasks, [], {}, blockers=[], now=NOW, metric_signals=metric_signals,
        config={"metric_off_target_pct": 1},
    )
    assert lenient.overall_status == "on_track"
    assert strict.overall_status == "at_risk"


def test_budget_overrun_threshold_config_override():
    tasks = [_task(updated_at=datetime(2026, 6, 10))]
    budget_signal = {"budget_amount": 10000.0, "total_spend": 10500.0, "overrun_pct": 5.0}
    lenient = classify_status(
        tasks, [], {}, blockers=[], now=NOW, budget_signal=budget_signal,
        config={"budget_burn_rate_overrun_pct": 10},
    )
    strict = classify_status(
        tasks, [], {}, blockers=[], now=NOW, budget_signal=budget_signal,
        config={"budget_burn_rate_overrun_pct": 1},
    )
    assert lenient.overall_status == "on_track"
    assert strict.overall_status == "off_track"
