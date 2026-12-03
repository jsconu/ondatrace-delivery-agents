from pmo_agents.portfolio_agent.daily_focus import compute_daily_focus


def _attention(project_id, project_name, reasons=None, reason_summary=None):
    entry = {"project_id": project_id, "project_name": project_name, "score": 10, "reasons": reasons or []}
    if reason_summary:
        entry["reason_summary"] = reason_summary
    return entry


def test_surfaces_highest_severity_open_risk_suggested_action():
    attention = [_attention("p1", "Website Redesign", reasons=["off_track (weight 30)"])]
    risks = {"p1": [{"severity": "high", "suggested_action": "Escalate to the vendor.", "risk_description": "Vendor delay"}]}
    result = compute_daily_focus(attention, risks, {}, {}, {})
    assert result[0]["action_text"] == "Escalate to the vendor."
    assert result[0]["headline"] == "off_track (weight 30)"


def test_pools_risks_and_issues_and_picks_the_more_severe_one():
    attention = [_attention("p1", "Website Redesign")]
    risks = {"p1": [{"severity": "medium", "suggested_action": "Monitor.", "risk_description": "x"}]}
    issues = {"p1": [{"severity": "critical", "suggested_action": "Fix the blocked task now.", "issue_description": "y"}]}
    result = compute_daily_focus(attention, risks, issues, {}, {})
    assert result[0]["action_text"] == "Fix the blocked task now."


def test_falls_back_to_description_when_no_suggested_action():
    attention = [_attention("p1", "Website Redesign")]
    risks = {"p1": [{"severity": "high", "suggested_action": None, "risk_description": "Vendor delay"}]}
    result = compute_daily_focus(attention, risks, {}, {}, {})
    assert result[0]["action_text"] == "Vendor delay"


def test_falls_back_to_pending_review_count_when_no_open_risk_or_issue():
    attention = [_attention("p2", "Mobile App Launch")]
    pending_updates = {"p2": [{"id": "u1"}, {"id": "u2"}]}
    pending_changes = {"p2": [{"id": "c1"}]}
    result = compute_daily_focus(attention, {}, {}, pending_updates, pending_changes)
    assert result[0]["action_text"] == "2 task update(s) and 1 milestone change request(s) waiting on your approval."


def test_falls_back_to_the_attention_needed_reason_itself_when_nothing_else_available():
    attention = [_attention("p3", "Quiet Project", reasons=["insufficient_data (weight 10)"])]
    result = compute_daily_focus(attention, {}, {}, {}, {})
    assert result[0]["action_text"] == "insufficient_data (weight 10)"


def test_headline_prefers_reason_summary_over_raw_reasons():
    attention = [_attention("p1", "Website Redesign", reasons=["off_track (weight 30)"], reason_summary="Vendor delay is blocking launch.")]
    result = compute_daily_focus(attention, {}, {}, {}, {})
    assert result[0]["headline"] == "Vendor delay is blocking launch."


def test_respects_max_items_and_preserves_attention_needed_order():
    attention = [_attention(f"p{i}", f"Project {i}") for i in range(8)]
    result = compute_daily_focus(attention, {}, {}, {}, {}, max_items=3)
    assert [item["project_id"] for item in result] == ["p0", "p1", "p2"]


def test_empty_attention_needed_returns_empty_list():
    assert compute_daily_focus([], {}, {}, {}, {}) == []
