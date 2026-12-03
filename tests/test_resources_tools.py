from datetime import date, timedelta

from pmo_agents.resources.tools import (
    create_allocation,
    create_time_entry,
    fetch_active_allocations_by_person,
    fetch_allocations,
    fetch_time_entries,
)


def _project(conn, org_id, name="Project"):
    row = conn.execute(
        "INSERT INTO projects (org_id, project_name) VALUES (%s, %s) RETURNING id", (org_id, name)
    ).fetchone()
    return str(row["id"])


def test_create_and_fetch_allocation(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    allocation_id = create_allocation(pg_conn, project_id, "Jane Doe", 20, date(2026, 1, 1), date(2026, 6, 1))

    rows = fetch_allocations(pg_conn, project_id)
    assert len(rows) == 1
    assert str(rows[0]["id"]) == allocation_id
    assert rows[0]["person_name"] == "Jane Doe"
    assert float(rows[0]["hours_per_week"]) == 20


def test_create_allocation_with_no_end_date(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    create_allocation(pg_conn, project_id, "Jane Doe", 10, date(2026, 1, 1))

    rows = fetch_allocations(pg_conn, project_id)
    assert rows[0]["end_date"] is None


def test_create_and_fetch_time_entry(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    entry_id = create_time_entry(pg_conn, project_id, "Jane Doe", 8, date(2026, 1, 5), "Worked on the dashboard")

    rows = fetch_time_entries(pg_conn, project_id)
    assert len(rows) == 1
    assert str(rows[0]["id"]) == entry_id
    assert float(rows[0]["hours"]) == 8
    assert rows[0]["notes"] == "Worked on the dashboard"


def test_fetch_active_allocations_by_person_sums_across_projects(pg_conn, org_id):
    project_a = _project(pg_conn, org_id, "Project A")
    project_b = _project(pg_conn, org_id, "Project B")
    as_of = date(2026, 3, 1)

    create_allocation(pg_conn, project_a, "Jane Doe", 25, date(2026, 1, 1), date(2026, 6, 1))
    create_allocation(pg_conn, project_b, "Jane Doe", 20, date(2026, 2, 1), date(2026, 5, 1))

    by_person = fetch_active_allocations_by_person(pg_conn, org_id, as_of)
    assert len(by_person["Jane Doe"]) == 2
    total = sum(float(a["hours_per_week"]) for a in by_person["Jane Doe"])
    assert total == 45


def test_fetch_active_allocations_excludes_before_start_date(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    create_allocation(pg_conn, project_id, "Jane Doe", 20, date(2026, 6, 1))  # starts in the future

    by_person = fetch_active_allocations_by_person(pg_conn, org_id, date(2026, 1, 1))
    assert "Jane Doe" not in by_person


def test_fetch_active_allocations_excludes_after_end_date(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    create_allocation(pg_conn, project_id, "Jane Doe", 20, date(2026, 1, 1), date(2026, 2, 1))

    by_person = fetch_active_allocations_by_person(pg_conn, org_id, date(2026, 6, 1))
    assert "Jane Doe" not in by_person


def test_fetch_active_allocations_includes_ongoing_no_end_date(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    create_allocation(pg_conn, project_id, "Jane Doe", 20, date(2026, 1, 1))

    by_person = fetch_active_allocations_by_person(pg_conn, org_id, date(2026, 1, 1) + timedelta(days=365))
    assert "Jane Doe" in by_person


def test_fetch_active_allocations_scoped_to_org(pg_conn, org_id):
    other_org_row = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()
    other_org_id = str(other_org_row["id"])
    other_project_id = _project(pg_conn, other_org_id)
    create_allocation(pg_conn, other_project_id, "Jane Doe", 20, date(2026, 1, 1))

    by_person = fetch_active_allocations_by_person(pg_conn, org_id, date(2026, 1, 1))
    assert by_person == {}



def test_allocation_email_is_normalized_and_used_as_capacity_identity(pg_conn, org_id):
    project_a = _project(pg_conn, org_id, "Project A")
    project_b = _project(pg_conn, org_id, "Project B")
    create_allocation(
        pg_conn, project_a, "Alex Smith", 25, date(2026, 1, 1),
        person_email="Alex@Example.com",
    )
    create_allocation(
        pg_conn, project_b, "Alexander Smith", 20, date(2026, 1, 1),
        person_email=" alex@example.com ",
    )
    by_person = fetch_active_allocations_by_person(pg_conn, org_id, date(2026, 3, 1))
    assert len(by_person) == 1
    key, allocations = next(iter(by_person.items()))
    assert key == "Alex Smith <alex@example.com>"
    assert len(allocations) == 2
    assert all(a["person_identity_key"] == "email:alex@example.com" for a in allocations)


def test_same_name_different_emails_are_separate_capacity_identities(pg_conn, org_id):
    project_a = _project(pg_conn, org_id, "Project A")
    project_b = _project(pg_conn, org_id, "Project B")
    create_allocation(pg_conn, project_a, "Alex Smith", 25, date(2026, 1, 1), person_email="one@example.com")
    create_allocation(pg_conn, project_b, "Alex Smith", 20, date(2026, 1, 1), person_email="two@example.com")
    by_person = fetch_active_allocations_by_person(pg_conn, org_id, date(2026, 3, 1))
    assert len(by_person) == 2


def test_invalid_allocation_email_is_rejected(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    import pytest
    with pytest.raises(ValueError, match="invalid resource email"):
        create_allocation(pg_conn, project_id, "Jane Doe", 20, date(2026, 1, 1), person_email="not-an-email")



def test_email_identity_display_name_is_deterministic_across_source_name_variants(pg_conn, org_id):
    project_a = _project(pg_conn, org_id, "Project A")
    project_b = _project(pg_conn, org_id, "Project B")
    create_allocation(
        pg_conn, project_a, "Alexander Smith", 20, date(2026, 1, 1),
        person_email="alex@example.com",
    )
    create_allocation(
        pg_conn, project_b, "Alex Smith", 20, date(2026, 1, 1),
        person_email="alex@example.com",
    )

    by_person = fetch_active_allocations_by_person(pg_conn, org_id, date(2026, 3, 1))
    assert list(by_person) == ["Alex Smith <alex@example.com>"]
