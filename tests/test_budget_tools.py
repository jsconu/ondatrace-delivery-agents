from datetime import date

from pmo_agents.budget.tools import (
    create_expense_entry,
    fetch_actual_spend,
    fetch_actual_spend_batch,
    fetch_budget_amounts_batch,
    fetch_expense_entries,
    set_budget_amount,
)
from pmo_agents.resources.tools import create_time_entry


def _project(conn, org_id, name="Project"):
    row = conn.execute(
        "INSERT INTO projects (org_id, project_name) VALUES (%s, %s) RETURNING id", (org_id, name)
    ).fetchone()
    return str(row["id"])


def test_create_and_fetch_expense_entry(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    entry_id = create_expense_entry(pg_conn, project_id, "Vendor invoice", 500, date(2026, 1, 5))

    rows = fetch_expense_entries(pg_conn, project_id)
    assert len(rows) == 1
    assert str(rows[0]["id"]) == entry_id
    assert float(rows[0]["amount"]) == 500
    assert rows[0]["description"] == "Vendor invoice"


def test_set_and_fetch_budget_amount(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    set_budget_amount(pg_conn, project_id, 10000)

    amounts = fetch_budget_amounts_batch(pg_conn, [project_id])
    assert amounts[project_id] == 10000.0


def test_fetch_budget_amounts_batch_none_for_unset(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    amounts = fetch_budget_amounts_batch(pg_conn, [project_id])
    assert amounts[project_id] is None


def test_fetch_budget_amounts_batch_empty_list(pg_conn):
    assert fetch_budget_amounts_batch(pg_conn, []) == {}


def test_fetch_actual_spend_sums_hours_times_rate_plus_expenses(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    create_time_entry(pg_conn, project_id, "Jane Doe", 10, date(2026, 1, 5))
    create_time_entry(pg_conn, project_id, "Jane Doe", 5, date(2026, 1, 6))
    create_expense_entry(pg_conn, project_id, "License fee", 200, date(2026, 1, 5))

    spend = fetch_actual_spend(pg_conn, project_id, hourly_rate=100)
    assert spend["total_hours"] == 15
    assert spend["labor_cost"] == 1500
    assert spend["expense_cost"] == 200
    assert spend["total_spend"] == 1700


def test_fetch_actual_spend_zero_for_no_data(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    spend = fetch_actual_spend(pg_conn, project_id, hourly_rate=100)
    assert spend == {"total_hours": 0, "labor_cost": 0, "expense_cost": 0.0, "total_spend": 0.0}


def test_fetch_actual_spend_batch_matches_single_project_calls(pg_conn, org_id):
    project_a = _project(pg_conn, org_id, "Project A")
    project_b = _project(pg_conn, org_id, "Project B")
    create_time_entry(pg_conn, project_a, "Jane Doe", 8, date(2026, 1, 5))
    create_expense_entry(pg_conn, project_b, "Vendor invoice", 300, date(2026, 1, 5))

    batch = fetch_actual_spend_batch(pg_conn, [project_a, project_b], hourly_rate=50)
    assert batch[project_a]["total_spend"] == 400
    assert batch[project_b]["total_spend"] == 300


def test_fetch_actual_spend_batch_empty_list(pg_conn):
    assert fetch_actual_spend_batch(pg_conn, [], hourly_rate=100) == {}
