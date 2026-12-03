from tests.fixtures.comms_fixtures import (
    seed_issue_log_row,
    seed_risk_register_row,
    seed_status_report_row,
)
from tests.fixtures.portfolio_fixtures import seed_project
from webapp.queries import classify_comms_type_and_urgency


def test_empty_source_refs_classify_as_general_low(pg_conn):
    assert classify_comms_type_and_urgency(pg_conn, []) == {"comms_type": "General Update", "urgency": "Low"}


def test_off_track_status_is_high_urgency_status_update(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    status_id = seed_status_report_row(pg_conn, project_id, overall_status="off_track")

    result = classify_comms_type_and_urgency(pg_conn, [{"source_type": "status", "source_id": status_id}])
    assert result == {"comms_type": "Status Update", "urgency": "High"}


def test_at_risk_status_is_medium_urgency(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    status_id = seed_status_report_row(pg_conn, project_id, overall_status="at_risk")

    result = classify_comms_type_and_urgency(pg_conn, [{"source_type": "status", "source_id": status_id}])
    assert result == {"comms_type": "Status Update", "urgency": "Medium"}


def test_on_track_status_is_low_urgency(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    status_id = seed_status_report_row(pg_conn, project_id, overall_status="on_track")

    result = classify_comms_type_and_urgency(pg_conn, [{"source_type": "status", "source_id": status_id}])
    assert result == {"comms_type": "Status Update", "urgency": "Low"}


def test_open_high_severity_risk_is_high_urgency(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    risk_id = seed_risk_register_row(pg_conn, project_id, severity="high", still_open=True)

    result = classify_comms_type_and_urgency(pg_conn, [{"source_type": "risk", "source_id": risk_id}])
    assert result == {"comms_type": "Risk Alert", "urgency": "High"}


def test_resolved_risk_no_longer_reads_as_high_urgency(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    risk_id = seed_risk_register_row(pg_conn, project_id, severity="high", still_open=False)

    result = classify_comms_type_and_urgency(pg_conn, [{"source_type": "risk", "source_id": risk_id}])
    assert result == {"comms_type": "Risk Alert", "urgency": "Low"}


def test_open_medium_severity_risk_is_medium_urgency(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    risk_id = seed_risk_register_row(pg_conn, project_id, severity="medium", still_open=True)

    result = classify_comms_type_and_urgency(pg_conn, [{"source_type": "risk", "source_id": risk_id}])
    assert result == {"comms_type": "Risk Alert", "urgency": "Medium"}


def test_open_critical_issue_is_high_urgency_issue_alert(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    issue_id = seed_issue_log_row(pg_conn, project_id, severity="critical", status="open")

    result = classify_comms_type_and_urgency(pg_conn, [{"source_type": "issue", "source_id": issue_id}])
    assert result == {"comms_type": "Issue Alert", "urgency": "High"}


def test_wont_fix_issue_is_low_urgency(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    issue_id = seed_issue_log_row(pg_conn, project_id, severity="critical", status="wont_fix")

    result = classify_comms_type_and_urgency(pg_conn, [{"source_type": "issue", "source_id": issue_id}])
    assert result == {"comms_type": "Issue Alert", "urgency": "Low"}


def test_multiple_source_types_combine_into_one_comms_type_label(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    status_id = seed_status_report_row(pg_conn, project_id, overall_status="on_track")
    risk_id = seed_risk_register_row(pg_conn, project_id, severity="low", still_open=True)

    result = classify_comms_type_and_urgency(
        pg_conn, [{"source_type": "status", "source_id": status_id}, {"source_type": "risk", "source_id": risk_id}],
    )
    assert result["comms_type"] == "Status Update + Risk Alert"
    assert result["urgency"] == "Low"


def test_worst_case_urgency_wins_across_multiple_sources(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    status_id = seed_status_report_row(pg_conn, project_id, overall_status="on_track")
    risk_id = seed_risk_register_row(pg_conn, project_id, severity="critical", still_open=True)

    result = classify_comms_type_and_urgency(
        pg_conn, [{"source_type": "status", "source_id": status_id}, {"source_type": "risk", "source_id": risk_id}],
    )
    assert result["urgency"] == "High"


def test_portfolio_source_with_empty_health_reads_low(pg_conn, org_id):
    from tests.fixtures.portfolio_fixtures import seed_portfolio_report_row

    report_id = seed_portfolio_report_row(pg_conn, org_id)
    result = classify_comms_type_and_urgency(pg_conn, [{"source_type": "portfolio", "source_id": report_id}])
    assert result == {"comms_type": "Portfolio Report", "urgency": "Low"}


def test_portfolio_source_with_an_off_track_project_reads_high(pg_conn, org_id):
    from tests.fixtures.portfolio_fixtures import seed_portfolio_report_row

    health = {"off_track": {"count": 1, "pct": 1.0}}
    report_id = seed_portfolio_report_row(pg_conn, org_id, portfolio_health=health)
    result = classify_comms_type_and_urgency(pg_conn, [{"source_type": "portfolio", "source_id": report_id}])
    assert result == {"comms_type": "Portfolio Report", "urgency": "High"}


def test_portfolio_source_with_only_an_at_risk_project_reads_medium(pg_conn, org_id):
    from tests.fixtures.portfolio_fixtures import seed_portfolio_report_row

    health = {"off_track": {"count": 0}, "at_risk": {"count": 1}}
    report_id = seed_portfolio_report_row(pg_conn, org_id, portfolio_health=health)
    result = classify_comms_type_and_urgency(pg_conn, [{"source_type": "portfolio", "source_id": report_id}])
    assert result == {"comms_type": "Portfolio Report", "urgency": "Medium"}


def test_a_ref_that_does_not_resolve_is_silently_skipped(pg_conn):
    result = classify_comms_type_and_urgency(
        pg_conn, [{"source_type": "risk", "source_id": "00000000-0000-0000-0000-000000000000"}],
    )
    assert result == {"comms_type": "Risk Alert", "urgency": "Low"}
