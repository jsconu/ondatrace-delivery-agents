from datetime import date, datetime

from pmo_agents.status_agent.changes import (
    compute_accomplishments,
    compute_blockers,
    compute_milestone_status_changes,
    fallback_narrative,
)

NOW = date(2026, 6, 15)


def test_blocker_first_seen_at_carried_forward_across_runs():
    tasks = [{"id": "t1", "title": "Blocked task", "status": "blocked", "owner": "Jane"}]

    run1 = compute_blockers(tasks, [], prior_report=None, now=date(2026, 6, 1))
    assert len(run1) == 1
    assert run1[0]["first_seen_at"] == date(2026, 6, 1)
    assert run1[0]["age_days"] == 0

    prior_report = {"blockers": run1}
    run2 = compute_blockers(tasks, [], prior_report=prior_report, now=NOW)
    assert run2[0]["first_seen_at"] == date(2026, 6, 1)
    assert run2[0]["age_days"] == 14


def test_blocker_disappears_once_unblocked():
    blocked_task = {"id": "t1", "title": "Task", "status": "blocked", "owner": "Jane"}
    run1 = compute_blockers([blocked_task], [], prior_report=None, now=date(2026, 6, 1))
    prior_report = {"blockers": run1}

    unblocked_task = {**blocked_task, "status": "in_progress"}
    run2 = compute_blockers([unblocked_task], [], prior_report=prior_report, now=NOW)
    assert run2 == []


def test_reblocking_after_resolution_is_a_new_event_not_a_continuation():
    task = {"id": "t1", "title": "Task", "status": "blocked", "owner": "Jane"}
    run1 = compute_blockers([task], [], prior_report=None, now=date(2026, 6, 1))
    prior_report_unblocked = {"blockers": []}  # was unblocked in between
    run2 = compute_blockers([task], [], prior_report=prior_report_unblocked, now=NOW)
    assert run2[0]["first_seen_at"] == NOW
    assert run2[0]["age_days"] == 0


def test_milestone_status_change_detects_change():
    milestones = [{"id": "m1", "name": "Launch", "status": "in_progress"}]
    prior_report = {"milestone_status": [{"id": "m1", "name": "Launch", "status": "not_started"}]}
    result = compute_milestone_status_changes(milestones, prior_report)
    assert result[0]["changed"] is True
    assert result[0]["previous_status"] == "not_started"


def test_milestone_status_change_no_change():
    milestones = [{"id": "m1", "name": "Launch", "status": "in_progress"}]
    prior_report = {"milestone_status": [{"id": "m1", "name": "Launch", "status": "in_progress"}]}
    result = compute_milestone_status_changes(milestones, prior_report)
    assert result[0]["changed"] is False


def test_milestone_status_change_first_time_seen_counts_as_changed():
    milestones = [{"id": "m1", "name": "Launch", "status": "in_progress"}]
    result = compute_milestone_status_changes(milestones, prior_report=None)
    assert result[0]["changed"] is True
    assert result[0]["previous_status"] is None


def test_accomplishments_diff_only_includes_tasks_done_since_prior_report():
    prior_report = {"created_at": datetime(2026, 6, 1)}
    tasks = [
        {"id": "t1", "title": "Done before", "status": "done", "updated_at": datetime(2026, 5, 20)},
        {"id": "t2", "title": "Done after", "status": "done", "updated_at": datetime(2026, 6, 10)},
    ]
    result = compute_accomplishments(tasks, prior_report, now=datetime(2026, 6, 15))
    ids = [a["task_id"] for a in result]
    assert "t2" in ids
    assert "t1" not in ids


def test_accomplishments_first_run_bootstrap_does_not_crash():
    tasks = [{"id": "t1", "title": "Done", "status": "done", "updated_at": datetime(2026, 6, 10)}]
    result = compute_accomplishments(tasks, prior_report=None, now=datetime(2026, 6, 15))
    assert len(result) == 1


def test_second_run_never_repeats_first_run_accomplishments():
    tasks_run1 = [{"id": "t1", "title": "First", "status": "done", "updated_at": datetime(2026, 6, 5)}]
    run1 = compute_accomplishments(tasks_run1, prior_report=None, now=datetime(2026, 6, 10))
    assert len(run1) == 1

    prior_report = {"created_at": datetime(2026, 6, 10)}
    tasks_run2 = tasks_run1 + [
        {"id": "t2", "title": "Second", "status": "done", "updated_at": datetime(2026, 6, 14)}
    ]
    run2 = compute_accomplishments(tasks_run2, prior_report, now=datetime(2026, 6, 15))
    ids = [a["task_id"] for a in run2]
    assert ids == ["t2"]  # t1 not repeated


def test_fallback_narrative_is_nonempty_and_mentions_status():
    text = fallback_narrative("at_risk", blockers=[{}], accomplishments=[], stale_items=[{}, {}])
    assert text.startswith("At risk: 0 accomplishments, 1 blocker and 2 stale items.")
