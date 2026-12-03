from datetime import date

from pmo_agents.metrics.tools import (
    create_metric_definition,
    create_metric_value,
    fetch_metric_definitions,
    fetch_metric_values,
    fetch_metrics_with_latest_values,
)


def _project(conn, org_id, name="Project"):
    row = conn.execute(
        "INSERT INTO projects (org_id, project_name) VALUES (%s, %s) RETURNING id", (org_id, name)
    ).fetchone()
    return str(row["id"])


def test_create_and_fetch_metric_definition(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    metric_id = create_metric_definition(
        pg_conn, project_id, "Sprint velocity", unit="points", target_value=40, direction="higher_is_better",
    )

    rows = fetch_metric_definitions(pg_conn, project_id)
    assert len(rows) == 1
    assert str(rows[0]["id"]) == metric_id
    assert rows[0]["name"] == "Sprint velocity"
    assert float(rows[0]["target_value"]) == 40


def test_create_metric_definition_with_no_target_or_direction(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    create_metric_definition(pg_conn, project_id, "Just tracking this")

    rows = fetch_metric_definitions(pg_conn, project_id)
    assert rows[0]["target_value"] is None
    assert rows[0]["direction"] is None


def test_create_and_fetch_metric_value(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    metric_id = create_metric_definition(pg_conn, project_id, "Defect rate")
    value_id = create_metric_value(pg_conn, metric_id, 3.5, date(2026, 1, 5), "Sprint 1")

    rows = fetch_metric_values(pg_conn, metric_id)
    assert len(rows) == 1
    assert str(rows[0]["id"]) == value_id
    assert float(rows[0]["value"]) == 3.5
    assert rows[0]["notes"] == "Sprint 1"


def test_fetch_metric_values_newest_first(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    metric_id = create_metric_definition(pg_conn, project_id, "Velocity")
    create_metric_value(pg_conn, metric_id, 10, date(2026, 1, 1))
    create_metric_value(pg_conn, metric_id, 20, date(2026, 1, 15))

    rows = fetch_metric_values(pg_conn, metric_id)
    assert [float(r["value"]) for r in rows] == [20, 10]


def test_fetch_metrics_with_latest_values_none_when_no_values_recorded(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    create_metric_definition(pg_conn, project_id, "Velocity", target_value=40, direction="higher_is_better")

    rows = fetch_metrics_with_latest_values(pg_conn, project_id)
    assert len(rows) == 1
    assert rows[0]["latest_value"] is None


def test_fetch_metrics_with_latest_values_returns_most_recent(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    metric_id = create_metric_definition(pg_conn, project_id, "Velocity", target_value=40, direction="higher_is_better")
    create_metric_value(pg_conn, metric_id, 10, date(2026, 1, 1))
    create_metric_value(pg_conn, metric_id, 30, date(2026, 2, 1))

    rows = fetch_metrics_with_latest_values(pg_conn, project_id)
    assert float(rows[0]["latest_value"]) == 30
    assert rows[0]["latest_recorded_date"] == date(2026, 2, 1)


def test_fetch_metrics_with_latest_values_scoped_to_project(pg_conn, org_id):
    project_a = _project(pg_conn, org_id, "Project A")
    project_b = _project(pg_conn, org_id, "Project B")
    create_metric_definition(pg_conn, project_a, "Velocity A")
    create_metric_definition(pg_conn, project_b, "Velocity B")

    rows = fetch_metrics_with_latest_values(pg_conn, project_a)
    assert len(rows) == 1
    assert rows[0]["name"] == "Velocity A"
