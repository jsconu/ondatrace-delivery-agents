from datetime import date

import pytest
import psycopg

from pmo_agents.schedule.tools import (
    create_dependency,
    create_milestone,
    create_task,
    create_tasks_bulk,
    update_milestone_status,
)
from tests.fixtures.portfolio_fixtures import seed_project


def test_create_task_persists_with_backlog_item_link(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    backlog_row = pg_conn.execute(
        "INSERT INTO backlog_items (project_id, title, description, type, scope_fit, "
        "scope_fit_reasoning, status) VALUES (%s, 'Epic A', 'd', 'epic', 'confirmed_in_scope', "
        "'r', 'backlog') RETURNING id",
        (project_id,),
    ).fetchone()
    backlog_item_id = str(backlog_row["id"])

    task_id = create_task(
        pg_conn, project_id, "Build the thing", owner="Jane", status="in_progress",
        due_date=date(2026, 3, 1), planned_start_date=date(2026, 2, 1),
        backlog_item_id=backlog_item_id,
    )

    row = pg_conn.execute("SELECT * FROM tasks WHERE id = %s", (task_id,)).fetchone()
    assert row["title"] == "Build the thing"
    assert row["owner"] == "Jane"
    assert row["status"] == "in_progress"
    assert row["due_date"] == date(2026, 3, 1)
    assert row["planned_start_date"] == date(2026, 2, 1)
    assert str(row["backlog_item_id"]) == backlog_item_id


def test_create_tasks_bulk_creates_one_task_per_nonblank_row(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    created = create_tasks_bulk(pg_conn, project_id, [
        {"title": "Task A", "owner": "Jane", "status": "in_progress",
         "planned_start_date": date(2026, 2, 1), "due_date": date(2026, 3, 1)},
        {"title": "Task B", "owner": None, "status": None,
         "planned_start_date": None, "due_date": None},
    ])

    assert created == 2
    rows = pg_conn.execute(
        "SELECT title, owner, status, due_date, planned_start_date FROM tasks "
        "WHERE project_id = %s ORDER BY title", (project_id,)
    ).fetchall()
    assert rows[0]["title"] == "Task A"
    assert rows[0]["owner"] == "Jane"
    assert rows[0]["status"] == "in_progress"
    assert rows[0]["due_date"] == date(2026, 3, 1)
    assert rows[0]["planned_start_date"] == date(2026, 2, 1)
    assert rows[1]["title"] == "Task B"
    assert rows[1]["owner"] is None
    assert rows[1]["status"] == "not_started"  # default, matching create_task's own default


def test_create_tasks_bulk_skips_blank_title_rows(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    created = create_tasks_bulk(pg_conn, project_id, [
        {"title": "", "owner": "Jane"},
        {"title": "   ", "owner": "Bob"},
        {"title": "Real Task"},
    ])

    assert created == 1
    rows = pg_conn.execute("SELECT title FROM tasks WHERE project_id = %s", (project_id,)).fetchall()
    assert [r["title"] for r in rows] == ["Real Task"]


def test_create_tasks_bulk_all_blank_creates_nothing(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    created = create_tasks_bulk(pg_conn, project_id, [{"title": ""}, {"title": "  "}])

    assert created == 0
    count = pg_conn.execute(
        "SELECT count(*) AS c FROM tasks WHERE project_id = %s", (project_id,)
    ).fetchone()["c"]
    assert count == 0


def test_create_milestone_persists(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    milestone_id = create_milestone(pg_conn, project_id, "Launch", target_date=date(2026, 4, 1), owner="Bob")

    row = pg_conn.execute("SELECT * FROM project_milestones WHERE id = %s", (milestone_id,)).fetchone()
    assert row["name"] == "Launch"
    assert row["target_date"] == date(2026, 4, 1)
    assert row["owner"] == "Bob"
    assert row["status"] == "planned"


def test_update_milestone_status_persists_and_returns_old_new_pair(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    milestone_id = create_milestone(pg_conn, project_id, "Launch", status="planned")

    result = update_milestone_status(pg_conn, project_id, milestone_id, "completed")

    assert result == {
        "updated": True, "old_status": "planned", "new_status": "completed", "name": "Launch",
    }
    row = pg_conn.execute("SELECT status FROM project_milestones WHERE id = %s", (milestone_id,)).fetchone()
    assert row["status"] == "completed"


def test_update_milestone_status_unknown_milestone_returns_error(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    result = update_milestone_status(
        pg_conn, project_id, "00000000-0000-0000-0000-000000000000", "completed"
    )

    assert result["updated"] is False
    assert "error" in result


def test_update_milestone_status_rejects_milestone_from_other_project(pg_conn, org_id):
    project_a = seed_project(pg_conn, org_id, "Project A")
    project_b = seed_project(pg_conn, org_id, "Project B")
    milestone_id = create_milestone(pg_conn, project_a, "Launch")

    result = update_milestone_status(pg_conn, project_b, milestone_id, "completed")

    assert result["updated"] is False
    row = pg_conn.execute("SELECT status FROM project_milestones WHERE id = %s", (milestone_id,)).fetchone()
    assert row["status"] == "planned"  # untouched


def test_create_dependency_succeeds_for_two_tasks_in_same_project(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_a = create_task(pg_conn, project_id, "Task A")
    task_b = create_task(pg_conn, project_id, "Task B")

    result = create_dependency(pg_conn, org_id, task_b, task_a)

    assert result["created"] is True
    row = pg_conn.execute(
        "SELECT * FROM task_dependencies WHERE task_id = %s AND depends_on_task_id = %s", (task_b, task_a)
    ).fetchone()
    assert row is not None


def test_create_dependency_succeeds_for_tasks_in_different_projects_same_org(pg_conn, org_id):
    """Phase 36: a task dependency may now legitimately cross two different projects, as long as
    both are in the same org -- this is what makes cross-project dependency-chain detection
    possible."""
    project_a = seed_project(pg_conn, org_id, "Project A")
    project_b = seed_project(pg_conn, org_id, "Project B")
    task_a = create_task(pg_conn, project_a, "Task A")
    task_b = create_task(pg_conn, project_b, "Task B")

    result = create_dependency(pg_conn, org_id, task_b, task_a)

    assert result["created"] is True
    row = pg_conn.execute(
        "SELECT * FROM task_dependencies WHERE task_id = %s AND depends_on_task_id = %s", (task_b, task_a)
    ).fetchone()
    assert row is not None


def test_create_dependency_fails_for_tasks_in_different_orgs(pg_conn, org_id):
    other_org_row = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()
    other_org_id = str(other_org_row["id"])
    project_a = seed_project(pg_conn, org_id, "Project A")
    project_b = seed_project(pg_conn, other_org_id, "Project B")
    task_a = create_task(pg_conn, project_a, "Task A")
    task_b = create_task(pg_conn, project_b, "Task B")

    result = create_dependency(pg_conn, org_id, task_b, task_a)

    assert result["created"] is False
    assert "error" in result
    count = pg_conn.execute("SELECT count(*) AS c FROM task_dependencies").fetchone()["c"]
    assert count == 0


def test_create_dependency_rejects_self_dependency(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_a = create_task(pg_conn, project_id, "Task A")

    result = create_dependency(pg_conn, org_id, task_a, task_a)

    assert result["created"] is False
    assert "error" in result


def test_create_dependency_rejects_duplicate(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_a = create_task(pg_conn, project_id, "Task A")
    task_b = create_task(pg_conn, project_id, "Task B")
    create_dependency(pg_conn, org_id, task_b, task_a)

    result = create_dependency(pg_conn, org_id, task_b, task_a)

    assert result["created"] is False
    assert "error" in result


def test_db_level_check_still_rejects_self_dependency_bypassing_the_app_layer(pg_conn, org_id):
    """Confirms the underlying task_dependencies CHECK (task_id <> depends_on_task_id) constraint
    still exists at the DB level, independent of create_dependency's own application-level guard."""
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_a = create_task(pg_conn, project_id, "Task A")

    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO task_dependencies (task_id, depends_on_task_id) VALUES (%s, %s)",
            (task_a, task_a),
        )
    pg_conn.rollback()
