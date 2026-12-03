from pmo_agents.resources.tools import create_allocation, create_time_entry
from tests.fixtures.portfolio_fixtures import seed_project


def test_resources_view_empty_state(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/resources")
    assert resp.status_code == 200
    assert "No allocations recorded for this project yet." in resp.text
    assert "No time entries recorded for this project yet." in resp.text


def test_resources_view_shows_seeded_allocation_and_time_entry(client, pg_conn, org_id):
    from datetime import date

    project_id = seed_project(pg_conn, org_id, "Project One")
    create_allocation(pg_conn, project_id, "Jane Doe", 20, date(2026, 1, 1))
    create_time_entry(pg_conn, project_id, "Jane Doe", 8, date(2026, 1, 5), "Worked on the dashboard")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/resources")
    assert resp.status_code == 200
    assert "Jane Doe" in resp.text
    assert "Worked on the dashboard" in resp.text


def test_create_allocation_via_form_persists(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/resources/allocations",
        data={"person_name": "Jane Doe", "hours_per_week": "25", "start_date": "2026-01-01"},
    )
    assert resp.status_code == 200  # follows the redirect
    assert "Jane Doe" in resp.text

    row = pg_conn.execute(
        "SELECT * FROM resource_allocations WHERE project_id = %s", (project_id,)
    ).fetchone()
    assert row is not None
    assert float(row["hours_per_week"]) == 25


def test_create_time_entry_via_form_persists(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/resources/time-entries",
        data={"person_name": "Jane Doe", "hours": "6", "entry_date": "2026-01-05"},
    )
    assert resp.status_code == 200
    assert "Jane Doe" in resp.text

    row = pg_conn.execute(
        "SELECT * FROM time_entries WHERE project_id = %s", (project_id,)
    ).fetchone()
    assert row is not None
    assert float(row["hours"]) == 6


def test_resources_view_bogus_project_id_404(client, org_id):
    resp = client.get(f"/orgs/{org_id}/projects/00000000-0000-0000-0000-000000000000/resources")
    assert resp.status_code == 404


def test_resources_view_project_from_other_org_404(client, pg_conn, org_id):
    other_org_row = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()
    other_org_id = str(other_org_row["id"])
    other_project_id = seed_project(pg_conn, other_org_id, "Someone Else's Project")

    resp = client.get(f"/orgs/{org_id}/projects/{other_project_id}/resources")
    assert resp.status_code == 404


def test_project_detail_links_to_resources_page(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert resp.status_code == 200
    assert f'/orgs/{org_id}/projects/{project_id}/resources' in resp.text


def test_resources_view_shows_no_budget_set_message(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/resources")
    assert resp.status_code == 200
    assert "No budget amount set for this project yet." in resp.text
    assert "No expenses recorded for this project yet." in resp.text


def test_set_budget_amount_via_form_persists(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/resources/budget",
        data={"budget_amount": "10000"},
    )
    assert resp.status_code == 200  # follows the redirect

    row = pg_conn.execute(
        "SELECT budget_amount FROM projects WHERE id = %s", (project_id,)
    ).fetchone()
    assert float(row["budget_amount"]) == 10000
    assert "10000" in resp.text


def test_create_expense_entry_via_form_persists(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/resources/expenses",
        data={"description": "Vendor invoice", "amount": "500", "entry_date": "2026-01-05"},
    )
    assert resp.status_code == 200
    assert "Vendor invoice" in resp.text

    row = pg_conn.execute(
        "SELECT * FROM expense_entries WHERE project_id = %s", (project_id,)
    ).fetchone()
    assert row is not None
    assert float(row["amount"]) == 500



def test_create_allocation_with_email_identity_via_form(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Identity Project")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/resources/allocations",
        data={
            "person_name": "Alex Smith",
            "person_email": "Alex@Example.com",
            "hours_per_week": "25",
            "start_date": "2026-01-01",
        },
    )
    assert resp.status_code == 200
    row = pg_conn.execute(
        "SELECT person_name, person_email FROM resource_allocations WHERE project_id = %s",
        (project_id,),
    ).fetchone()
    assert row["person_name"] == "Alex Smith"
    assert row["person_email"] == "alex@example.com"
    assert "alex@example.com" in resp.text



def test_invalid_resource_email_returns_400(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Identity Project")
    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/resources/allocations",
        data={
            "person_name": "Alex Smith",
            "person_email": "not-an-email",
            "hours_per_week": "25",
            "start_date": "2026-01-01",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 400
    assert pg_conn.execute(
        "SELECT count(*) AS n FROM resource_allocations WHERE project_id = %s",
        (project_id,),
    ).fetchone()["n"] == 0
