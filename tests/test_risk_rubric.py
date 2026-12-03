from datetime import date, datetime, timedelta

from pmo_agents.risk_agent.rubric import (
    apply_milestone_proximity_tightening,
    customer_facing_from_evidence,
    dedupe_against_known_risks,
    detect_dependency_chain_risks,
    detect_ownerless_risks,
    detect_ownerless_tasks_fallback,
    detect_reopened_work_risks,
    detect_scope_creep_risk,
    detect_slack_erosion_risks,
    detect_technical_debt_by_task,
    detect_technical_debt_from_comms,
)

NOW = date(2026, 6, 15)


def _task(id, title="Task", status="in_progress", due_date=None, created_at=None, reopened_count=0,
          owner=None, updated_at=None, backlog_item_id=None, customer_facing=False,
          planned_start_date=None):
    return {
        "id": id, "title": title, "status": status, "due_date": due_date,
        "created_at": created_at or datetime(2026, 1, 1), "reopened_count": reopened_count,
        "owner": owner, "updated_at": updated_at or (created_at or datetime(2026, 1, 1)),
        "backlog_item_id": backlog_item_id, "customer_facing": customer_facing,
        "planned_start_date": planned_start_date,
    }


def test_linear_chain_of_three_overdue_tasks_collapses_to_one_entry():
    tasks = [
        _task("a", "A", due_date=date(2026, 6, 1)),
        _task("b", "B", due_date=date(2026, 6, 2)),
        _task("c", "C", due_date=date(2026, 6, 3)),
    ]
    dependencies = [
        {"task_id": "b", "depends_on_task_id": "a"},
        {"task_id": "c", "depends_on_task_id": "b"},
    ]
    risks = detect_dependency_chain_risks(tasks, dependencies, NOW)
    assert len(risks) == 1
    risk = list(risks.values())[0]
    evidence_ids = {e["task_id"] for e in risk["evidence"]}
    assert evidence_ids == {"a", "b", "c"}


def test_isolated_overdue_task_with_no_dependents_produces_no_entry():
    tasks = [_task("a", due_date=date(2026, 6, 1))]
    risks = detect_dependency_chain_risks(tasks, [], NOW)
    assert risks == {}


def test_dependency_chain_severity_scales_with_config():
    tasks = [_task("a", due_date=date(2026, 6, 1)), _task("b", due_date=date(2026, 6, 2))]
    dependencies = [{"task_id": "b", "depends_on_task_id": "a"}]
    lenient = detect_dependency_chain_risks(tasks, dependencies, NOW, config={"dependency_chain_high_days": 100})
    strict = detect_dependency_chain_risks(tasks, dependencies, NOW, config={"dependency_chain_high_days": 1})
    lenient_severity = list(lenient.values())[0]["severity"]
    strict_severity = list(strict.values())[0]["severity"]
    assert lenient_severity != strict_severity


def test_slack_erosion_flags_negative_buffer_as_high_severity():
    tasks = [
        _task("a", "Predecessor", due_date=date(2026, 6, 20)),
        _task("b", "Successor", planned_start_date=date(2026, 6, 18)),  # starts BEFORE predecessor is due
    ]
    dependencies = [{"task_id": "b", "depends_on_task_id": "a"}]
    risks = detect_slack_erosion_risks(tasks, dependencies, NOW)
    key = "slack_erosion:a:b"
    assert key in risks
    assert risks[key]["severity"] == "high"
    assert risks[key]["category"] == "schedule"


def test_slack_erosion_severity_tiers_by_buffer_size():
    def _risk_for_buffer(buffer_days):
        tasks = [
            _task("a", due_date=date(2026, 6, 20)),
            _task("b", planned_start_date=date(2026, 6, 20) + timedelta(days=buffer_days)),
        ]
        dependencies = [{"task_id": "b", "depends_on_task_id": "a"}]
        return detect_slack_erosion_risks(tasks, dependencies, NOW)["slack_erosion:a:b"]

    assert _risk_for_buffer(0)["severity"] == "high"
    assert _risk_for_buffer(2)["severity"] == "medium"
    assert _risk_for_buffer(6)["severity"] == "low"


def test_slack_erosion_not_flagged_with_healthy_buffer():
    tasks = [
        _task("a", due_date=date(2026, 6, 20)),
        _task("b", planned_start_date=date(2026, 6, 30)),  # comfortable 10-day buffer
    ]
    dependencies = [{"task_id": "b", "depends_on_task_id": "a"}]
    assert detect_slack_erosion_risks(tasks, dependencies, NOW) == {}


def test_slack_erosion_skips_already_overdue_predecessor():
    # detect_dependency_chain_risks already covers this case -- avoid double-reporting.
    tasks = [
        _task("a", due_date=date(2026, 6, 1)),  # already overdue relative to NOW
        _task("b", planned_start_date=date(2026, 6, 2)),
    ]
    dependencies = [{"task_id": "b", "depends_on_task_id": "a"}]
    assert detect_slack_erosion_risks(tasks, dependencies, NOW) == {}


def test_slack_erosion_skips_done_predecessor_or_successor():
    tasks = [
        _task("a", due_date=date(2026, 6, 20), status="done"),
        _task("b", planned_start_date=date(2026, 6, 18)),
    ]
    dependencies = [{"task_id": "b", "depends_on_task_id": "a"}]
    assert detect_slack_erosion_risks(tasks, dependencies, NOW) == {}


def test_slack_erosion_skips_when_dates_missing():
    tasks = [_task("a"), _task("b")]  # no due_date/planned_start_date at all
    dependencies = [{"task_id": "b", "depends_on_task_id": "a"}]
    assert detect_slack_erosion_risks(tasks, dependencies, NOW) == {}


def test_slack_erosion_evidence_customer_facing_via_either_endpoint():
    tasks = [
        _task("a", due_date=date(2026, 6, 20), customer_facing=True),
        _task("b", planned_start_date=date(2026, 6, 18)),
    ]
    dependencies = [{"task_id": "b", "depends_on_task_id": "a"}]
    risks = detect_slack_erosion_risks(tasks, dependencies, NOW)
    tasks_by_id = {str(t["id"]): t for t in tasks}
    assert customer_facing_from_evidence(risks["slack_erosion:a:b"]["evidence"], tasks_by_id) is True


def test_ownerless_only_flagged_past_age_threshold():
    young = [{"item_type": "task", "item_id": "t1", "title": "T1", "owner": None, "age_days": 1}]
    old = [{"item_type": "task", "item_id": "t2", "title": "T2", "owner": None, "age_days": 10}]
    assert detect_ownerless_risks(young, NOW) == {}
    assert len(detect_ownerless_risks(old, NOW)) == 1


def test_ownerless_ignores_blockers_with_an_owner():
    blockers = [{"item_type": "task", "item_id": "t1", "title": "T1", "owner": "Jane", "age_days": 30}]
    assert detect_ownerless_risks(blockers, NOW) == {}


def test_technical_debt_flagged_on_done_task_with_clustered_phrases():
    tasks = [_task("t1", status="done")]
    updates_by_task = {
        "t1": [
            {"update_text": "just a temporary fix for now"},
            {"update_text": "will need to revisit this later"},
        ]
    }
    risks = detect_technical_debt_by_task(tasks, updates_by_task)
    assert "technical_debt:task:t1" in risks


def test_technical_debt_not_flagged_on_single_mention():
    tasks = [_task("t1", status="done")]
    updates_by_task = {"t1": [{"update_text": "temporary fix for now"}]}
    risks = detect_technical_debt_by_task(tasks, updates_by_task)
    assert risks == {}


def test_technical_debt_from_comms_attributes_to_matching_task_title():
    tasks = [_task("t1", title="Payment gateway integration")]
    comms = [
        {"source": "slack", "body": "Payment gateway integration has a temporary fix in place"},
        {"source": "slack", "body": "the workaround for now on Payment gateway integration still stands"},
    ]
    risks = detect_technical_debt_from_comms(comms, tasks, project_id="p1")
    assert "technical_debt:task:t1" in risks


def test_technical_debt_from_comms_unattributed_accumulates_project_wide():
    tasks = [_task("t1", title="Something else entirely")]
    comms = [
        {"source": "slack", "body": "this is a real quick hack for the deploy pipeline"},
        {"source": "slack", "body": "another stopgap measure was applied to the deploy pipeline"},
    ]
    risks = detect_technical_debt_from_comms(comms, tasks, project_id="p1")
    assert "technical_debt:project:p1" in risks


def test_scope_creep_flags_when_untraceable_rate_exceeds_threshold():
    scope_in = [{"text": "Reporting dashboard", "confidence": "confirmed"}]
    tasks = [
        _task("t1", title="Unrelated feature X", created_at=datetime(2026, 6, 1)),
        _task("t2", title="Unrelated feature Y", created_at=datetime(2026, 6, 2)),
        _task("t3", title="Unrelated feature Z", created_at=datetime(2026, 6, 3)),
        _task("t4", title="Reporting dashboard export", created_at=datetime(2026, 6, 4)),
    ]
    risks = detect_scope_creep_risk(tasks, scope_in, NOW, project_id="p1")
    assert "scope_creep:p1" in risks


def test_scope_creep_not_flagged_below_minimum_sample_size():
    scope_in = [{"text": "Reporting dashboard", "confidence": "confirmed"}]
    tasks = [_task("t1", title="Unrelated feature X", created_at=datetime(2026, 6, 1))]
    risks = detect_scope_creep_risk(tasks, scope_in, NOW, project_id="p1")
    assert risks == {}


def test_scope_creep_excludes_tasks_that_went_through_backlog_planning():
    # PM-interview-calibrated (2026-09-01): a task with a backlog_item_id already went through
    # Backlog/BA's own scope_fit judgment -- re-checking its title against scope_in here would
    # false-positive on legitimate technical/infra work that doesn't share the charter's wording.
    scope_in = [{"text": "Reporting dashboard", "confidence": "confirmed"}]
    tasks = [
        _task("t1", title="Unrelated feature X", created_at=datetime(2026, 6, 1), backlog_item_id="bi-1"),
        _task("t2", title="Unrelated feature Y", created_at=datetime(2026, 6, 2), backlog_item_id="bi-2"),
        _task("t3", title="Unrelated feature Z", created_at=datetime(2026, 6, 3), backlog_item_id="bi-3"),
        _task("t4", title="Reporting dashboard export", created_at=datetime(2026, 6, 4), backlog_item_id="bi-4"),
    ]
    risks = detect_scope_creep_risk(tasks, scope_in, NOW, project_id="p1")
    assert risks == {}  # same fixture as the flagging test below, minus backlog_item_id -- no flag now


def test_scope_creep_skipped_entirely_when_no_scope_in_defined():
    tasks = [
        _task("t1", title="X", created_at=datetime(2026, 6, 1)),
        _task("t2", title="Y", created_at=datetime(2026, 6, 2)),
        _task("t3", title="Z", created_at=datetime(2026, 6, 3)),
    ]
    risks = detect_scope_creep_risk(tasks, [], NOW, project_id="p1")
    assert risks == {}


def test_reopened_work_flagged_at_or_above_threshold():
    tasks = [_task("t1", reopened_count=1), _task("t2", reopened_count=0)]
    risks = detect_reopened_work_risks(tasks)
    assert "reopened_work:t1" in risks
    assert "reopened_work:t2" not in risks


def test_reopened_work_severity_tiers_reflect_pm_calibration():
    # PM-interview-calibrated (2026-09-01): 1-3 reopens is churn (low), 4-5 is a real problem
    # (medium), 6+ is a hard escalation (high) -- reopened_work_min_count itself stays 1, so a row
    # is still created at count=1, just at low severity.
    tasks = [_task("t1", reopened_count=1), _task("t4", reopened_count=4), _task("t6", reopened_count=6)]
    risks = detect_reopened_work_risks(tasks)
    assert risks["reopened_work:t1"]["severity"] == "low"
    assert risks["reopened_work:t4"]["severity"] == "medium"
    assert risks["reopened_work:t6"]["severity"] == "high"


def test_dedupe_suppresses_near_match_to_known_risk():
    candidates = {"scope_creep:p1": {"risk_key": "scope_creep:p1", "risk_description": "Vendor integration keeps slipping the schedule"}}
    known_risks = [{"text": "Vendor integration may slip the schedule", "confidence": "confirmed"}]
    kept, suppressed = dedupe_against_known_risks(candidates, known_risks)
    assert kept == {}
    assert len(suppressed) == 1


def test_dedupe_does_not_suppress_dissimilar_risk():
    candidates = {"reopened_work:t1": {"risk_key": "reopened_work:t1", "risk_description": "Task X reopened 3 times"}}
    known_risks = [{"text": "Vendor pricing may increase next quarter", "confidence": "confirmed"}]
    kept, suppressed = dedupe_against_known_risks(candidates, known_risks)
    assert "reopened_work:t1" in kept
    assert suppressed == []


def test_ownerless_fallback_flags_blocked_task_with_no_owner_via_updated_at_proxy():
    tasks = [_task("t1", status="blocked", owner=None, updated_at=datetime(2026, 6, 1))]
    risks = detect_ownerless_tasks_fallback(tasks, {}, NOW)
    assert "ownerless:task:t1" in risks
    assert risks["ownerless:task:t1"]["evidence"][0]["age_source"] == "updated_at_proxy"


def test_ownerless_fallback_below_age_threshold_is_not_flagged():
    tasks = [_task("t1", status="blocked", owner=None, updated_at=datetime(2026, 6, 14))]
    risks = detect_ownerless_tasks_fallback(tasks, {}, NOW)
    assert risks == {}


def test_ownerless_fallback_ignores_blocked_task_with_an_owner():
    tasks = [_task("t1", status="blocked", owner="Jane", updated_at=datetime(2026, 1, 1))]
    risks = detect_ownerless_tasks_fallback(tasks, {}, NOW)
    assert risks == {}


def test_ownerless_fallback_ignores_non_blocked_statuses():
    tasks = [_task("t1", status="in_progress", owner=None, updated_at=datetime(2026, 1, 1))]
    risks = detect_ownerless_tasks_fallback(tasks, {}, NOW)
    assert risks == {}


def test_ownerless_fallback_uses_first_detected_date_when_existing_row_present():
    # updated_at is recent (would fail the age threshold on its own), but a prior risk_register
    # row's first_detected_date is old enough -- the real date wins over the same-run proxy.
    tasks = [_task("t1", status="blocked", owner=None, updated_at=datetime(2026, 6, 14))]
    first_detected_dates = {"ownerless:task:t1": date(2026, 6, 1)}
    risks = detect_ownerless_tasks_fallback(tasks, first_detected_dates, NOW)
    assert "ownerless:task:t1" in risks
    assert risks["ownerless:task:t1"]["evidence"][0]["age_source"] == "first_detected_date"
    assert risks["ownerless:task:t1"]["evidence"][0]["age_days"] == 14


def test_ownerless_fallback_risk_key_matches_status_backed_format():
    tasks = [_task("t1", status="blocked", owner=None, updated_at=datetime(2026, 6, 1))]
    fallback_risks = detect_ownerless_tasks_fallback(tasks, {}, NOW)
    status_backed_blockers = [{"item_type": "task", "item_id": "t1", "title": "Task", "owner": None, "age_days": 14}]
    status_backed_risks = detect_ownerless_risks(status_backed_blockers, NOW)
    assert set(fallback_risks.keys()) == set(status_backed_risks.keys())


def test_ownerless_fallback_respects_config_override():
    tasks = [_task("t1", status="blocked", owner=None, updated_at=datetime(2026, 6, 13))]  # 2 days old
    lenient = detect_ownerless_tasks_fallback(tasks, {}, NOW, config={"ownerless_min_age_days": 1})
    strict = detect_ownerless_tasks_fallback(tasks, {}, NOW, config={"ownerless_min_age_days": 10})
    assert "ownerless:task:t1" in lenient
    assert strict == {}


def test_milestone_proximity_tightening_escalates_each_tier_by_one():
    candidates = {
        "low1": {"severity": "low"}, "medium1": {"severity": "medium"}, "high1": {"severity": "high"},
    }
    tightened = apply_milestone_proximity_tightening(candidates, milestone_proximity_days=5, config={})
    assert tightened["low1"]["severity"] == "medium"
    assert tightened["medium1"]["severity"] == "high"
    assert tightened["high1"]["severity"] == "critical"  # first path in this codebase to reach it


def test_milestone_proximity_tightening_none_leaves_candidates_untouched():
    candidates = {"a": {"severity": "low"}}
    tightened = apply_milestone_proximity_tightening(candidates, milestone_proximity_days=None, config={})
    assert tightened["a"]["severity"] == "low"


def test_milestone_proximity_tightening_beyond_threshold_leaves_candidates_untouched():
    candidates = {"a": {"severity": "low"}}
    tightened = apply_milestone_proximity_tightening(candidates, milestone_proximity_days=30, config={})
    assert tightened["a"]["severity"] == "low"


def test_milestone_proximity_tightening_respects_config_override():
    lenient = apply_milestone_proximity_tightening(
        {"a": {"severity": "low"}}, milestone_proximity_days=20, config={"milestone_proximity_tighten_days": 30}
    )
    strict = apply_milestone_proximity_tightening(
        {"a": {"severity": "low"}}, milestone_proximity_days=20, config={"milestone_proximity_tighten_days": 7}
    )
    assert lenient["a"]["severity"] == "medium"  # within the widened 30-day window
    assert strict["a"]["severity"] == "low"  # outside the narrowed 7-day window


def test_customer_facing_from_evidence_true_via_task_id():
    tasks_by_id = {"a": _task("a", customer_facing=True), "b": _task("b", customer_facing=False)}
    evidence = [{"task_id": "b"}, {"task_id": "a"}]
    assert customer_facing_from_evidence(evidence, tasks_by_id) is True


def test_customer_facing_from_evidence_false_when_no_task_is_customer_facing():
    tasks_by_id = {"a": _task("a", customer_facing=False), "b": _task("b", customer_facing=False)}
    evidence = [{"task_id": "a"}, {"task_id": "b"}]
    assert customer_facing_from_evidence(evidence, tasks_by_id) is False


def test_customer_facing_from_evidence_via_item_id_fallback():
    # ownerless (status-backed) evidence shape uses item_type/item_id, not task_id.
    tasks_by_id = {"t9": _task("t9", customer_facing=True)}
    evidence = [{"item_type": "task", "item_id": "t9", "title": "T9"}]
    assert customer_facing_from_evidence(evidence, tasks_by_id) is True


def test_customer_facing_from_evidence_ignores_non_task_item_type():
    tasks_by_id = {"m1": _task("m1", customer_facing=True)}
    evidence = [{"item_type": "milestone", "item_id": "m1", "title": "M1"}]
    assert customer_facing_from_evidence(evidence, tasks_by_id) is False


def test_technical_debt_from_comms_evidence_includes_task_id_for_customer_facing_tagging():
    tasks = [_task("t1", title="Payment gateway integration", customer_facing=True)]
    comms = [
        {"source": "slack", "body": "Payment gateway integration has a temporary fix in place"},
        {"source": "slack", "body": "the workaround for now on Payment gateway integration still stands"},
    ]
    risks = detect_technical_debt_from_comms(comms, tasks, project_id="p1")
    evidence = risks["technical_debt:task:t1"]["evidence"]
    tasks_by_id = {str(t["id"]): t for t in tasks}
    assert customer_facing_from_evidence(evidence, tasks_by_id) is True
