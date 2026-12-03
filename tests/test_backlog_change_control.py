from datetime import date, timedelta

from pmo_agents.backlog_ba import change_control
from pmo_agents.backlog_ba.tools import _create_or_update_item
from pmo_agents.schedule.tools import create_milestone


def _project(conn, org_id):
    row = conn.execute("INSERT INTO projects (org_id) VALUES (%s) RETURNING id", (org_id,)).fetchone()
    return str(row["id"])


def _committed_milestone(conn, project_id, name="Launch", status="planned"):
    return create_milestone(conn, project_id, name, target_date=date.today() + timedelta(days=30), status=status)


def _uncommitted_milestone(conn, project_id, name="Someday"):
    return create_milestone(conn, project_id, name, target_date=None)


def _seed_backlog_item(conn, project_id, **overrides):
    fields = {
        "title": "Item", "description": "desc", "type": "story", "scope_fit": "confirmed_in_scope",
        "scope_fit_reasoning": "reason", "status": "backlog", "linked_milestone_id": None,
    }
    fields.update(overrides)
    row = conn.execute(
        "INSERT INTO backlog_items (project_id, title, description, type, scope_fit, "
        "scope_fit_reasoning, status, linked_milestone_id, acceptance_criteria) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, '[]') RETURNING id",
        (
            project_id, fields["title"], fields["description"], fields["type"], fields["scope_fit"],
            fields["scope_fit_reasoning"], fields["status"], fields["linked_milestone_id"],
        ),
    ).fetchone()
    return str(row["id"])


# --- determine_milestone_impact ------------------------------------------------------------

def test_new_item_linked_to_committed_milestone_triggers_impact(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    milestone_id = _committed_milestone(pg_conn, project_id)

    impact = change_control.determine_milestone_impact(
        pg_conn, project_id, None, {"linked_milestone_id": milestone_id, "scope_fit": "confirmed_in_scope"},
    )
    assert impact == {"milestone_id": milestone_id, "milestone_name": "Launch", "change_type": "new_item"}


def test_new_item_linked_to_uncommitted_milestone_no_impact(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    milestone_id = _uncommitted_milestone(pg_conn, project_id)

    impact = change_control.determine_milestone_impact(
        pg_conn, project_id, None, {"linked_milestone_id": milestone_id, "scope_fit": "confirmed_in_scope"},
    )
    assert impact is None


def test_new_item_linked_to_done_milestone_no_impact(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    milestone_id = _committed_milestone(pg_conn, project_id, status="done")

    impact = change_control.determine_milestone_impact(
        pg_conn, project_id, None, {"linked_milestone_id": milestone_id, "scope_fit": "confirmed_in_scope"},
    )
    assert impact is None


def test_existing_item_reassigned_away_from_committed_milestone_cites_old_one(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    milestone_id = _committed_milestone(pg_conn, project_id, name="Old Milestone")
    item_id = _seed_backlog_item(pg_conn, project_id, linked_milestone_id=milestone_id)
    existing_item = {"linked_milestone_id": milestone_id, "scope_fit": "confirmed_in_scope"}

    impact = change_control.determine_milestone_impact(
        pg_conn, project_id, existing_item,
        {"linked_milestone_id": None, "scope_fit": "confirmed_in_scope"},
    )
    assert impact == {"milestone_id": milestone_id, "milestone_name": "Old Milestone", "change_type": "update"}


def test_existing_item_scope_fit_change_alone_triggers_impact(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    milestone_id = _committed_milestone(pg_conn, project_id)
    existing_item = {"linked_milestone_id": milestone_id, "scope_fit": "confirmed_in_scope"}

    impact = change_control.determine_milestone_impact(
        pg_conn, project_id, existing_item, {"scope_fit": "out_of_scope"},
    )
    assert impact["milestone_id"] == milestone_id


def test_existing_item_pure_field_edit_no_impact_even_when_milestone_linked(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    milestone_id = _committed_milestone(pg_conn, project_id)
    existing_item = {"linked_milestone_id": milestone_id, "scope_fit": "confirmed_in_scope"}

    impact = change_control.determine_milestone_impact(
        pg_conn, project_id, existing_item,
        {"title": "New title", "description": "New desc", "scope_fit": "confirmed_in_scope"},
    )
    assert impact is None


# --- queue_milestone_change -----------------------------------------------------------------

def test_queue_milestone_change_creates_a_pending_row(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    milestone_id = _committed_milestone(pg_conn, project_id)
    tool_input = {"title": "New item", "description": "d", "type": "story",
                  "scope_fit": "confirmed_in_scope", "scope_fit_reasoning": "r",
                  "linked_milestone_id": milestone_id}

    result = change_control.queue_milestone_change(
        pg_conn, project_id, tool_input, {"milestone_id": milestone_id, "milestone_name": "Launch", "change_type": "new_item"},
    )
    assert result["queued_for_approval"] is True
    assert "already_pending" not in result

    row = pg_conn.execute(
        "SELECT status, change_type FROM milestone_change_requests WHERE id = %s", (result["change_request_id"],)
    ).fetchone()
    assert row["status"] == "pending"
    assert row["change_type"] == "new_item"


def test_second_proposal_for_same_existing_item_and_milestone_is_already_pending(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    milestone_id = _committed_milestone(pg_conn, project_id)
    item_id = _seed_backlog_item(pg_conn, project_id, linked_milestone_id=milestone_id)
    tool_input = {"backlog_item_id": item_id, "title": "Item", "description": "d", "type": "story",
                  "scope_fit": "out_of_scope", "scope_fit_reasoning": "r"}
    impact = {"milestone_id": milestone_id, "milestone_name": "Launch", "change_type": "update"}

    first = change_control.queue_milestone_change(pg_conn, project_id, tool_input, impact)
    assert "change_request_id" in first

    second = change_control.queue_milestone_change(pg_conn, project_id, tool_input, impact)
    assert second["already_pending"] is True

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM milestone_change_requests WHERE project_id = %s AND status = 'pending'",
        (project_id,),
    ).fetchone()["n"]
    assert count == 1


def test_two_new_item_proposals_under_same_milestone_both_create_rows(pg_conn, org_id):
    """Documented v1 gap: no dedup for brand-new-item proposals (backlog_item_id IS NULL)."""
    project_id = _project(pg_conn, org_id)
    milestone_id = _committed_milestone(pg_conn, project_id)
    impact = {"milestone_id": milestone_id, "milestone_name": "Launch", "change_type": "new_item"}
    tool_input = {"title": "New item", "description": "d", "type": "story",
                  "scope_fit": "confirmed_in_scope", "scope_fit_reasoning": "r"}

    change_control.queue_milestone_change(pg_conn, project_id, tool_input, impact)
    change_control.queue_milestone_change(pg_conn, project_id, tool_input, impact)

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM milestone_change_requests WHERE project_id = %s", (project_id,)
    ).fetchone()["n"]
    assert count == 2


# --- apply / reject ---------------------------------------------------------------------

def test_apply_pending_milestone_change_replays_a_new_item(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    milestone_id = _committed_milestone(pg_conn, project_id)
    tool_input = {"title": "Approved new item", "description": "d", "type": "story",
                  "scope_fit": "confirmed_in_scope", "scope_fit_reasoning": "r",
                  "linked_milestone_id": milestone_id, "acceptance_criteria": ["works"]}
    impact = {"milestone_id": milestone_id, "milestone_name": "Launch", "change_type": "new_item"}
    queued = change_control.queue_milestone_change(pg_conn, project_id, tool_input, impact)

    result = change_control.apply_pending_milestone_change(pg_conn, project_id, queued["change_request_id"], "pm@example.com")
    assert result["applied"] is True
    assert result["backlog_item_id"] is not None

    row = pg_conn.execute(
        "SELECT title FROM backlog_items WHERE id = %s", (result["backlog_item_id"],)
    ).fetchone()
    assert row["title"] == "Approved new item"

    log_row = pg_conn.execute(
        "SELECT status, reviewed_by, reviewed_at FROM milestone_change_requests WHERE id = %s",
        (queued["change_request_id"],),
    ).fetchone()
    assert log_row["status"] == "approved"
    assert log_row["reviewed_by"] == "pm@example.com"
    assert log_row["reviewed_at"] is not None


def test_apply_pending_milestone_change_replays_an_update(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    milestone_id = _committed_milestone(pg_conn, project_id)
    item_id = _seed_backlog_item(pg_conn, project_id, linked_milestone_id=milestone_id, title="Original")
    tool_input = {"backlog_item_id": item_id, "title": "Original", "description": "d",
                  "type": "story", "scope_fit": "out_of_scope", "scope_fit_reasoning": "descoped",
                  "acceptance_criteria": ["works"]}
    impact = {"milestone_id": milestone_id, "milestone_name": "Launch", "change_type": "update"}
    queued = change_control.queue_milestone_change(pg_conn, project_id, tool_input, impact)

    result = change_control.apply_pending_milestone_change(pg_conn, project_id, queued["change_request_id"], "pm@example.com")
    assert result["applied"] is True

    row = pg_conn.execute("SELECT scope_fit FROM backlog_items WHERE id = %s", (item_id,)).fetchone()
    assert row["scope_fit"] == "out_of_scope"


def test_apply_pending_milestone_change_bogus_request_id_fails(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    result = change_control.apply_pending_milestone_change(
        pg_conn, project_id, "00000000-0000-0000-0000-000000000000", "pm@example.com",
    )
    assert result["applied"] is False
    assert "error" in result


def test_reject_pending_milestone_change_flips_status_and_is_idempotent(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    milestone_id = _committed_milestone(pg_conn, project_id)
    tool_input = {"title": "New item", "description": "d", "type": "story",
                  "scope_fit": "confirmed_in_scope", "scope_fit_reasoning": "r"}
    impact = {"milestone_id": milestone_id, "milestone_name": "Launch", "change_type": "new_item"}
    queued = change_control.queue_milestone_change(pg_conn, project_id, tool_input, impact)

    first = change_control.reject_pending_milestone_change(pg_conn, project_id, queued["change_request_id"], "pm@example.com")
    assert first["rejected"] is True

    second = change_control.reject_pending_milestone_change(pg_conn, project_id, queued["change_request_id"], "pm@example.com")
    assert second["rejected"] is False

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM backlog_items WHERE project_id = %s", (project_id,)
    ).fetchone()["n"]
    assert count == 0


# --- the gate wired into _create_or_update_item itself --------------------------------------

def test_create_or_update_item_queues_instead_of_writing_when_gated(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    milestone_id = _committed_milestone(pg_conn, project_id)

    result = _create_or_update_item(pg_conn, project_id, {
        "title": "Gated item", "description": "d", "type": "story",
        "scope_fit": "confirmed_in_scope", "scope_fit_reasoning": "r",
        "linked_milestone_id": milestone_id, "acceptance_criteria": ["works"],
    })
    assert result["queued_for_approval"] is True

    item_count = pg_conn.execute(
        "SELECT count(*) AS n FROM backlog_items WHERE project_id = %s", (project_id,)
    ).fetchone()["n"]
    assert item_count == 0


def test_create_or_update_item_bypass_gate_writes_directly(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    milestone_id = _committed_milestone(pg_conn, project_id)

    result = _create_or_update_item(pg_conn, project_id, {
        "title": "Gated item", "description": "d", "type": "story",
        "scope_fit": "confirmed_in_scope", "scope_fit_reasoning": "r",
        "linked_milestone_id": milestone_id, "acceptance_criteria": ["works"],
    }, bypass_gate=True)
    assert result["action"] == "created"
