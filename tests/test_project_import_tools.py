from datetime import date

from pmo_agents.project_import.tools import (
    create_milestone_from_import,
    create_project_from_import,
    delete_staged_upload,
    fetch_import_lineage_projects,
    fetch_project_import_mode,
    fetch_staged_upload,
    record_import_lineage,
    stage_upload,
    upsert_backlog_item_from_import,
    upsert_task_from_import,
)
from tests.fixtures.portfolio_fixtures import seed_project


def test_create_project_from_import_is_finalized(pg_conn, org_id):
    project_id = create_project_from_import(pg_conn, org_id, "Imported Project")
    row = pg_conn.execute(
        "SELECT project_name, status, finalized_at FROM projects WHERE id = %s", (project_id,)
    ).fetchone()
    assert row["project_name"] == "Imported Project"
    assert row["status"] == "finalized"
    assert row["finalized_at"] is not None


def test_upsert_backlog_item_from_import_creates_then_updates_by_external_id(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P")
    record = {
        "title": "Story A", "description": "d1", "type": "story",
        "effort_estimate": "M", "customer_facing": False, "external_id": "PROJ-1",
    }
    item_id, was_created = upsert_backlog_item_from_import(pg_conn, project_id, record)
    assert was_created is True

    record["title"] = "Story A (updated)"
    record["customer_facing"] = True
    item_id_2, was_created_2 = upsert_backlog_item_from_import(pg_conn, project_id, record)
    assert was_created_2 is False
    assert item_id_2 == item_id

    row = pg_conn.execute(
        "SELECT title, customer_facing, scope_fit, status FROM backlog_items WHERE id = %s", (item_id,)
    ).fetchone()
    assert row["title"] == "Story A (updated)"
    assert row["customer_facing"] is True
    assert row["scope_fit"] == "confirmed_in_scope"
    assert row["status"] == "backlog"


def test_upsert_backlog_item_from_import_without_external_id_always_creates_fresh(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P")
    record = {"title": "No id", "description": None, "type": "task", "effort_estimate": None,
               "customer_facing": False, "external_id": None}
    id1, _ = upsert_backlog_item_from_import(pg_conn, project_id, record)
    id2, _ = upsert_backlog_item_from_import(pg_conn, project_id, record)
    assert id1 != id2


def test_upsert_task_from_import_creates_then_updates_by_external_id(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P")
    record = {
        "title": "Ship it", "owner": "Jane", "status": "in_progress",
        "due_date": date(2026, 1, 15), "planned_start_date": None, "external_id": "PROJ-2",
    }
    task_id, was_created = upsert_task_from_import(pg_conn, project_id, record)
    assert was_created is True

    record["owner"] = "Bob"
    task_id_2, was_created_2 = upsert_task_from_import(pg_conn, project_id, record)
    assert was_created_2 is False
    assert task_id_2 == task_id

    row = pg_conn.execute("SELECT owner FROM tasks WHERE id = %s", (task_id,)).fetchone()
    assert row["owner"] == "Bob"


def test_upsert_task_from_import_without_external_id_always_creates_fresh(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P")
    record = {"title": "No id", "owner": None, "status": "not_started",
               "due_date": None, "planned_start_date": None, "external_id": None}
    id1, _ = upsert_task_from_import(pg_conn, project_id, record)
    id2, _ = upsert_task_from_import(pg_conn, project_id, record)
    assert id1 != id2


def test_create_milestone_from_import_uses_due_date_or_planned_start(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P")
    milestone_id = create_milestone_from_import(
        pg_conn, project_id,
        {"title": "Launch", "owner": "Jane", "due_date": None, "planned_start_date": date(2026, 3, 1)},
    )
    row = pg_conn.execute(
        "SELECT name, target_date, owner FROM project_milestones WHERE id = %s", (milestone_id,)
    ).fetchone()
    assert row["name"] == "Launch"
    assert row["target_date"] == date(2026, 3, 1)
    assert row["owner"] == "Jane"


def test_fetch_import_lineage_projects_excludes_intake_built_projects(pg_conn, org_id):
    imported_id = seed_project(pg_conn, org_id, "Imported")
    seed_project(pg_conn, org_id, "Intake-built")  # never appears in project_imports
    record_import_lineage(pg_conn, imported_id, org_id, "agile", "Jira export")

    lineage = fetch_import_lineage_projects(pg_conn, org_id)
    assert len(lineage) == 1
    assert str(lineage[0]["id"]) == imported_id


def test_record_import_lineage_upserts_bumping_last_imported_at(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P")
    record_import_lineage(pg_conn, project_id, org_id, "waterfall", "Jira export")
    first = pg_conn.execute(
        "SELECT last_imported_at FROM project_imports WHERE project_id = %s", (project_id,)
    ).fetchone()

    record_import_lineage(pg_conn, project_id, org_id, "waterfall", "Azure DevOps export")
    rows = pg_conn.execute(
        "SELECT source_label, last_imported_at FROM project_imports WHERE project_id = %s", (project_id,)
    ).fetchall()
    assert len(rows) == 1
    assert rows[0]["source_label"] == "Azure DevOps export"
    assert rows[0]["last_imported_at"] >= first["last_imported_at"]


def test_fetch_project_import_mode_returns_stored_mode_or_none(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P")
    other_project_id = seed_project(pg_conn, org_id, "Other")
    record_import_lineage(pg_conn, project_id, org_id, "agile", None)

    assert fetch_project_import_mode(pg_conn, org_id, project_id) == "agile"
    assert fetch_project_import_mode(pg_conn, org_id, other_project_id) is None


def test_stage_and_fetch_and_delete_upload_round_trip(pg_conn, org_id):
    user_row = pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('stager@example.com', 'x') RETURNING id"
    ).fetchone()
    upload_id = stage_upload(
        pg_conn, org_id, str(user_row["id"]), None, "agile", "export.csv",
        ["Summary"], [{"Summary": "A"}], "jira",
    )
    upload = fetch_staged_upload(pg_conn, org_id, upload_id)
    assert upload is not None
    assert upload["headers"] == ["Summary"]
    assert upload["raw_rows"] == [{"Summary": "A"}]
    assert upload["detected_profile"] == "jira"

    delete_staged_upload(pg_conn, upload_id)
    assert fetch_staged_upload(pg_conn, org_id, upload_id) is None
