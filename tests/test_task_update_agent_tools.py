from dataclasses import dataclass, field
from datetime import date

import pytest
import psycopg

from pmo_agents.task_update_agent.tools import (
    apply_pending_task_update,
    fetch_native_tasks,
    fetch_pending_task_updates,
    fetch_pending_task_updates_with_milestone_impact,
    fetch_task_update_history,
    fetch_tasks_with_milestone_links,
    reject_pending_task_update,
    suggest_task_update,
)
from tests.fixtures.portfolio_fixtures import seed_project
from tests.fixtures.risk_fixtures import seed_task_dependency
from tests.fixtures.status_fixtures import seed_milestone, seed_task


@dataclass
class _FakeCtx:
    project_id: str
    operating_mode: str
    native_tasks_by_id: dict
    applied_count: int = 0
    suggested_count: int = 0


def _ctx_for(conn, project_id: str, operating_mode: str) -> _FakeCtx:
    tasks = fetch_native_tasks(conn, project_id)
    return _FakeCtx(
        project_id=project_id, operating_mode=operating_mode,
        native_tasks_by_id={str(t["id"]): t for t in tasks},
    )


def test_fetch_native_tasks_excludes_connector_synced_task(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    native_id = seed_task(pg_conn, project_id, "Native task")
    pg_conn.execute(
        "INSERT INTO tasks (project_id, title, external_source, external_id) "
        "VALUES (%s, 'Synced task', 'conn1', 'ext-1')",
        (project_id,),
    )

    tasks = fetch_native_tasks(pg_conn, project_id)

    ids = {str(t["id"]) for t in tasks}
    assert native_id in ids
    assert len(tasks) == 1


def test_suggest_task_update_autonomous_applies_immediately(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_id = seed_task(pg_conn, project_id, "Ship widget", status="in_progress")
    ctx = _ctx_for(pg_conn, project_id, "autonomous")

    result = suggest_task_update(pg_conn, ctx, task_id, "status", "done", "Comms says it shipped.")

    assert result["applied"] is True
    row = pg_conn.execute("SELECT status FROM tasks WHERE id = %s", (task_id,)).fetchone()
    assert row["status"] == "done"

    log_row = pg_conn.execute(
        "SELECT * FROM task_update_log WHERE id = %s", (result["log_id"],)
    ).fetchone()
    assert log_row["status"] == "auto_applied"
    assert log_row["previous_value"] == "in_progress"
    assert log_row["new_value"] == "done"


def test_suggest_task_update_coaching_queues_pending_task_untouched(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_id = seed_task(pg_conn, project_id, "Ship widget", status="in_progress")
    ctx = _ctx_for(pg_conn, project_id, "coaching")

    result = suggest_task_update(pg_conn, ctx, task_id, "status", "done", "Comms says it shipped.")

    assert result["suggested"] is True
    row = pg_conn.execute("SELECT status FROM tasks WHERE id = %s", (task_id,)).fetchone()
    assert row["status"] == "in_progress"  # untouched

    log_row = pg_conn.execute(
        "SELECT * FROM task_update_log WHERE id = %s", (result["log_id"],)
    ).fetchone()
    assert log_row["status"] == "pending"


def test_suggest_task_update_unknown_task_id_rejected(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    ctx = _ctx_for(pg_conn, project_id, "autonomous")

    result = suggest_task_update(
        pg_conn, ctx, "00000000-0000-0000-0000-000000000000", "status", "done", "r"
    )

    assert "error" in result
    count = pg_conn.execute("SELECT count(*) AS n FROM task_update_log").fetchone()["n"]
    assert count == 0


def test_suggest_task_update_rejects_status_value_outside_known_vocabulary(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_id = seed_task(pg_conn, project_id, "Ship widget", status="in_progress")
    ctx = _ctx_for(pg_conn, project_id, "autonomous")

    result = suggest_task_update(pg_conn, ctx, task_id, "status", "completed", "r")

    assert "error" in result
    row = pg_conn.execute("SELECT status FROM tasks WHERE id = %s", (task_id,)).fetchone()
    assert row["status"] == "in_progress"  # untouched
    count = pg_conn.execute("SELECT count(*) AS n FROM task_update_log").fetchone()["n"]
    assert count == 0


def test_suggest_task_update_duplicate_pending_is_skipped(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_id = seed_task(pg_conn, project_id, "Ship widget", status="in_progress")
    ctx = _ctx_for(pg_conn, project_id, "coaching")

    first = suggest_task_update(pg_conn, ctx, task_id, "status", "done", "First mention.")
    second = suggest_task_update(pg_conn, ctx, task_id, "status", "blocked", "Second mention.")

    assert first["suggested"] is True
    assert second.get("skipped") is True
    count = pg_conn.execute(
        "SELECT count(*) AS n FROM task_update_log WHERE task_id = %s AND field = 'status'", (task_id,)
    ).fetchone()["n"]
    assert count == 1


def test_duplicate_pending_insert_bypassing_the_function_is_rejected_by_db(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_id = seed_task(pg_conn, project_id, "Ship widget")
    pg_conn.execute(
        "INSERT INTO task_update_log (project_id, task_id, field, rationale) "
        "VALUES (%s, %s, 'status', 'r1')",
        (project_id, task_id),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute(
            "INSERT INTO task_update_log (project_id, task_id, field, rationale) "
            "VALUES (%s, %s, 'status', 'r2')",
            (project_id, task_id),
        )
    pg_conn.rollback()


def test_apply_pending_task_update_applies_write_and_flips_approved(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_id = seed_task(pg_conn, project_id, "Ship widget", status="in_progress")
    ctx = _ctx_for(pg_conn, project_id, "coaching")
    result = suggest_task_update(pg_conn, ctx, task_id, "status", "done", "r")

    apply_result = apply_pending_task_update(pg_conn, project_id, result["log_id"], "Jane Doe")

    assert apply_result["applied"] is True
    row = pg_conn.execute("SELECT status FROM tasks WHERE id = %s", (task_id,)).fetchone()
    assert row["status"] == "done"
    log_row = pg_conn.execute(
        "SELECT status, reviewed_by FROM task_update_log WHERE id = %s", (result["log_id"],)
    ).fetchone()
    assert log_row["status"] == "approved"
    assert log_row["reviewed_by"] == "Jane Doe"


def test_apply_pending_task_update_rejects_when_current_value_has_drifted(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_id = seed_task(pg_conn, project_id, "Ship widget", status="in_progress")
    ctx = _ctx_for(pg_conn, project_id, "coaching")
    result = suggest_task_update(pg_conn, ctx, task_id, "status", "done", "r")

    # The task's value drifts (e.g. a later auto-applied change) before this suggestion is reviewed.
    pg_conn.execute("UPDATE tasks SET status = 'blocked' WHERE id = %s", (task_id,))

    apply_result = apply_pending_task_update(pg_conn, project_id, result["log_id"], "Jane Doe")

    assert apply_result["applied"] is False
    assert "error" in apply_result
    row = pg_conn.execute("SELECT status FROM tasks WHERE id = %s", (task_id,)).fetchone()
    assert row["status"] == "blocked"  # never overwritten with stale context


def test_reject_pending_task_update_never_touches_tasks(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_id = seed_task(pg_conn, project_id, "Ship widget", status="in_progress")
    ctx = _ctx_for(pg_conn, project_id, "coaching")
    result = suggest_task_update(pg_conn, ctx, task_id, "status", "done", "r")

    reject_result = reject_pending_task_update(pg_conn, project_id, result["log_id"], "Jane Doe")

    assert reject_result["rejected"] is True
    row = pg_conn.execute("SELECT status FROM tasks WHERE id = %s", (task_id,)).fetchone()
    assert row["status"] == "in_progress"

    # idempotent-safe: rejecting again is a no-op, not an error
    second = reject_pending_task_update(pg_conn, project_id, result["log_id"], "Jane Doe")
    assert second["rejected"] is False


def test_date_field_update_round_trips_correctly(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_id = seed_task(pg_conn, project_id, "Ship widget", due_date=date(2026, 1, 1))
    ctx = _ctx_for(pg_conn, project_id, "autonomous")

    result = suggest_task_update(pg_conn, ctx, task_id, "due_date", "2026-02-15", "Slipped per comms.")

    assert result["applied"] is True
    row = pg_conn.execute("SELECT due_date FROM tasks WHERE id = %s", (task_id,)).fetchone()
    assert row["due_date"] == date(2026, 2, 15)
    log_row = pg_conn.execute(
        "SELECT previous_value, new_value FROM task_update_log WHERE id = %s", (result["log_id"],)
    ).fetchone()
    assert log_row["previous_value"] == "2026-01-01"
    assert log_row["new_value"] == "2026-02-15"


def test_fetch_pending_and_history_functions(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_id = seed_task(pg_conn, project_id, "Ship widget", status="in_progress")
    ctx = _ctx_for(pg_conn, project_id, "coaching")
    suggest_task_update(pg_conn, ctx, task_id, "status", "done", "r")

    pending = fetch_pending_task_updates(pg_conn, project_id)
    assert len(pending) == 1
    assert pending[0]["task_title"] == "Ship widget"

    history = fetch_task_update_history(pg_conn, project_id)
    assert len(history) == 1


def _link_task_to_new_milestone(conn, project_id, task_id, milestone_name="Launch"):
    """No existing fixture wires a task -> backlog_item -> milestone chain; wires it directly
    (backlog_items only requires project_id, per its own schema)."""
    milestone_id = seed_milestone(conn, project_id, milestone_name)
    backlog_item_id = conn.execute(
        "INSERT INTO backlog_items (project_id, linked_milestone_id) VALUES (%s, %s) RETURNING id",
        (project_id, milestone_id),
    ).fetchone()["id"]
    conn.execute("UPDATE tasks SET backlog_item_id = %s WHERE id = %s", (backlog_item_id, task_id))
    return str(milestone_id)


def test_fetch_tasks_with_milestone_links_follows_the_backlog_item_join(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    linked_task = seed_task(pg_conn, project_id, "Linked task")
    unlinked_task = seed_task(pg_conn, project_id, "Unlinked task")
    milestone_id = _link_task_to_new_milestone(pg_conn, project_id, linked_task, "Launch")

    rows = {str(r["id"]): r for r in fetch_tasks_with_milestone_links(pg_conn, project_id)}

    assert str(rows[linked_task]["linked_milestone_id"]) == milestone_id
    assert rows[linked_task]["linked_milestone_name"] == "Launch"
    assert rows[unlinked_task]["linked_milestone_id"] is None


def test_pending_task_updates_carry_their_upstream_milestone_impact(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    upstream_task = seed_task(pg_conn, project_id, "Design API", status="in_progress")
    downstream_task = seed_task(pg_conn, project_id, "Build UI", status="not_started")
    seed_task_dependency(pg_conn, downstream_task, upstream_task)  # downstream depends on upstream
    milestone_id = _link_task_to_new_milestone(pg_conn, project_id, downstream_task, "Launch")

    ctx = _ctx_for(pg_conn, project_id, "coaching")
    suggest_task_update(pg_conn, ctx, upstream_task, "status", "done", "r")

    (pending_row,) = fetch_pending_task_updates_with_milestone_impact(pg_conn, project_id)

    assert pending_row["upstream_milestones"] == [{"milestone_id": milestone_id, "milestone_name": "Launch"}]


def test_a_task_with_no_downstream_milestone_gets_an_empty_impact_list(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_id = seed_task(pg_conn, project_id, "Isolated task", status="in_progress")
    ctx = _ctx_for(pg_conn, project_id, "coaching")
    suggest_task_update(pg_conn, ctx, task_id, "status", "done", "r")

    (pending_row,) = fetch_pending_task_updates_with_milestone_impact(pg_conn, project_id)

    assert pending_row["upstream_milestones"] == []


def test_customer_facing_task_update_queues_even_in_autonomous_mode(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_id = seed_task(pg_conn, project_id, "Customer launch task", status="in_progress")
    backlog_item_id = pg_conn.execute(
        "INSERT INTO backlog_items (project_id, customer_facing) VALUES (%s, true) RETURNING id",
        (project_id,),
    ).fetchone()["id"]
    pg_conn.execute(
        "UPDATE tasks SET backlog_item_id = %s WHERE id = %s",
        (backlog_item_id, task_id),
    )
    ctx = _ctx_for(pg_conn, project_id, "autonomous")

    result = suggest_task_update(
        pg_conn, ctx, task_id, "status", "done", "Evidence says the task is complete."
    )

    assert result["suggested"] is True
    assert "Customer-facing" in result["policy_reason"]
    row = pg_conn.execute("SELECT status FROM tasks WHERE id = %s", (task_id,)).fetchone()
    assert row["status"] == "in_progress"

    log_row = pg_conn.execute(
        "SELECT status FROM task_update_log WHERE id = %s", (result["log_id"],)
    ).fetchone()
    assert log_row["status"] == "pending"
