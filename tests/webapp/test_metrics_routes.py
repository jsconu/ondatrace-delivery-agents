from datetime import date

from pmo_agents.metrics.tools import create_metric_definition, create_metric_value
from tests.fixtures.portfolio_fixtures import seed_project


def test_metrics_view_empty_state(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/metrics")
    assert resp.status_code == 200
    assert "No metrics defined for this project yet." in resp.text


def test_metrics_view_shows_seeded_definition_and_value(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    metric_id = create_metric_definition(
        pg_conn, project_id, "Sprint velocity", unit="points", target_value=40, direction="higher_is_better",
    )
    create_metric_value(pg_conn, metric_id, 30, date(2026, 1, 5), "Sprint 1")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/metrics")
    assert resp.status_code == 200
    assert "Sprint velocity" in resp.text
    assert "Sprint 1" in resp.text
    assert "No values recorded for this metric yet." not in resp.text


def test_create_metric_definition_via_form_persists(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/metrics/definitions",
        data={"name": "Defect rate", "unit": "%", "target_value": "5", "direction": "lower_is_better"},
    )
    assert resp.status_code == 200  # follows the redirect
    assert "Defect rate" in resp.text

    row = pg_conn.execute(
        "SELECT * FROM metric_definitions WHERE project_id = %s", (project_id,)
    ).fetchone()
    assert row is not None
    assert float(row["target_value"]) == 5


def test_create_metric_definition_with_no_target_or_direction(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/metrics/definitions",
        data={"name": "Just tracking this"},
    )
    assert resp.status_code == 200

    row = pg_conn.execute(
        "SELECT * FROM metric_definitions WHERE project_id = %s", (project_id,)
    ).fetchone()
    assert row["target_value"] is None
    assert row["direction"] is None


def test_create_metric_value_via_form_persists(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    metric_id = create_metric_definition(pg_conn, project_id, "Velocity")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/metrics/{metric_id}/values",
        data={"value": "25", "recorded_date": "2026-01-05"},
    )
    assert resp.status_code == 200
    assert "25" in resp.text

    row = pg_conn.execute(
        "SELECT * FROM metric_values WHERE metric_id = %s", (metric_id,)
    ).fetchone()
    assert row is not None
    assert float(row["value"]) == 25


def test_metrics_view_bogus_project_id_404(client, org_id):
    resp = client.get(f"/orgs/{org_id}/projects/00000000-0000-0000-0000-000000000000/metrics")
    assert resp.status_code == 404


def test_metrics_view_project_from_other_org_404(client, pg_conn, org_id):
    other_org_row = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()
    other_org_id = str(other_org_row["id"])
    other_project_id = seed_project(pg_conn, other_org_id, "Someone Else's Project")

    resp = client.get(f"/orgs/{org_id}/projects/{other_project_id}/metrics")
    assert resp.status_code == 404


def test_project_detail_links_to_metrics_page(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert resp.status_code == 200
    assert f'/orgs/{org_id}/projects/{project_id}/metrics' in resp.text
