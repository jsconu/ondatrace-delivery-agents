import psycopg
import pytest

EXPECTED_TABLES = {
    "orgs",
    "org_entitlements",
    "projects",
    "project_stakeholders",
    "project_milestones",
    "intake_sessions",
    "backlog_items",
    "scope_decisions_queue",
    "tasks",
    "task_dependencies",
    "task_updates",
    "comms_log",
    "status_reports",
    "risk_register",
    "portfolio_reports",
    "comms_drafts",
    "orchestration_log",
    "agent_config",
    "org_connectors",
    "comms_deliveries",
    "users",
    "user_orgs",
    "sessions",
    "user_consents",
    "inbox_messages",
    "project_suggestions",
    "issue_log",
    "task_update_log",
    "notifications",
    "milestone_change_requests",
    "project_retrospectives",
    "help_sessions",
    "resource_allocations",
    "time_entries",
    "expense_entries",
    "metric_definitions",
    "metric_values",
    "agent_billing_plans",
    "stripe_webhook_events",
    "page_feedback",
    "oauth_states",
    "point_events",
    "badges",
    "user_badges",
    "user_level_themes",
    "merch_products",
    "merch_orders",
    "user_calendar_connections",
    "milestone_calendar_events",
    "user_email_connections",
    "user_docs_connections",
    "doc_exports",
    "project_import_uploads",
    "project_imports",
    "password_reset_tokens",
    "project_groups",
    "project_group_memberships",
    "rate_limit_attempts",
    "job_runs",
    "pending_connector_syncs",
}


def test_all_expected_tables_exist(pg_conn):
    rows = pg_conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
    ).fetchall()
    actual = {row["table_name"] for row in rows}
    missing = EXPECTED_TABLES - actual
    assert not missing, f"missing tables: {missing}"


def test_agent_config_global_default_unique_index_enforced(pg_conn):
    pg_conn.execute(
        "INSERT INTO agent_config (agent_name, config_key, config_value, org_id) "
        "VALUES ('intake', 'question_tree', '{}'::jsonb, NULL)"
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute(
            "INSERT INTO agent_config (agent_name, config_key, config_value, org_id) "
            "VALUES ('intake', 'question_tree', '{}'::jsonb, NULL)"
        )


def test_agent_config_org_specific_unique_index_enforced(pg_conn, org_id):
    pg_conn.execute(
        "INSERT INTO agent_config (agent_name, config_key, config_value, org_id) "
        "VALUES ('intake', 'question_tree', '{}'::jsonb, %s)",
        (org_id,),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute(
            "INSERT INTO agent_config (agent_name, config_key, config_value, org_id) "
            "VALUES ('intake', 'question_tree', '{}'::jsonb, %s)",
            (org_id,),
        )


def test_intake_sessions_project_uidx_enforced(pg_conn, org_id):
    project_row = pg_conn.execute(
        "INSERT INTO projects (org_id) VALUES (%s) RETURNING id", (org_id,)
    ).fetchone()
    pg_conn.execute(
        "INSERT INTO intake_sessions (project_id, org_id) VALUES (%s, %s)",
        (project_row["id"], org_id),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute(
            "INSERT INTO intake_sessions (project_id, org_id) VALUES (%s, %s)",
            (project_row["id"], org_id),
        )


def test_backlog_items_priority_history_columns_exist(pg_conn):
    rows = pg_conn.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'backlog_items'"
    ).fetchall()
    columns = {row["column_name"] for row in rows}
    assert "priority_rank_previous" in columns
    assert "stale_cycle_count" in columns


def test_tasks_reopened_count_column_exists(pg_conn):
    rows = pg_conn.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'tasks'"
    ).fetchall()
    columns = {row["column_name"] for row in rows}
    assert "reopened_count" in columns


def test_tasks_reopen_trigger_increments_count(pg_conn, org_id):
    project_row = pg_conn.execute(
        "INSERT INTO projects (org_id) VALUES (%s) RETURNING id", (org_id,)
    ).fetchone()
    task_row = pg_conn.execute(
        "INSERT INTO tasks (project_id, title, status) VALUES (%s, 'T', 'done') RETURNING id",
        (project_row["id"],),
    ).fetchone()
    pg_conn.execute("UPDATE tasks SET status = 'in_progress' WHERE id = %s", (task_row["id"],))
    row = pg_conn.execute(
        "SELECT reopened_count FROM tasks WHERE id = %s", (task_row["id"],)
    ).fetchone()
    assert row["reopened_count"] == 1


def test_risk_register_project_key_unique_index_enforced(pg_conn, org_id):
    project_row = pg_conn.execute(
        "INSERT INTO projects (org_id) VALUES (%s) RETURNING id", (org_id,)
    ).fetchone()
    pg_conn.execute(
        "INSERT INTO risk_register (project_id, risk_key, risk_description) VALUES (%s, 'k', 'd')",
        (project_row["id"],),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute(
            "INSERT INTO risk_register (project_id, risk_key, risk_description) VALUES (%s, 'k', 'd2')",
            (project_row["id"],),
        )


def test_issue_log_project_key_unique_index_enforced(pg_conn, org_id):
    project_row = pg_conn.execute(
        "INSERT INTO projects (org_id) VALUES (%s) RETURNING id", (org_id,)
    ).fetchone()
    pg_conn.execute(
        "INSERT INTO issue_log (project_id, issue_key, issue_description) VALUES (%s, 'k', 'd')",
        (project_row["id"],),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute(
            "INSERT INTO issue_log (project_id, issue_key, issue_description) VALUES (%s, 'k', 'd2')",
            (project_row["id"],),
        )


def test_issue_log_status_check_enforced(pg_conn, org_id):
    project_row = pg_conn.execute(
        "INSERT INTO projects (org_id) VALUES (%s) RETURNING id", (org_id,)
    ).fetchone()
    pg_conn.execute(
        "INSERT INTO issue_log (project_id, issue_key, status) VALUES (%s, 'k1', 'resolved')",
        (project_row["id"],),
    )
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO issue_log (project_id, issue_key, status) VALUES (%s, 'k2', 'bogus_status')",
            (project_row["id"],),
        )


def test_tasks_external_identity_unique_index_enforced(pg_conn, org_id):
    project_row = pg_conn.execute(
        "INSERT INTO projects (org_id) VALUES (%s) RETURNING id", (org_id,)
    ).fetchone()
    pg_conn.execute(
        "INSERT INTO tasks (project_id, title, external_source, external_id) "
        "VALUES (%s, 'T1', 'conn1', 'ext-1')",
        (project_row["id"],),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute(
            "INSERT INTO tasks (project_id, title, external_source, external_id) "
            "VALUES (%s, 'T2', 'conn1', 'ext-1')",
            (project_row["id"],),
        )


def test_comms_log_external_identity_unique_index_enforced(pg_conn, org_id):
    project_row = pg_conn.execute(
        "INSERT INTO projects (org_id) VALUES (%s) RETURNING id", (org_id,)
    ).fetchone()
    pg_conn.execute(
        "INSERT INTO comms_log (project_id, body, external_source, external_id) "
        "VALUES (%s, 'hi', 'conn1', 'msg-1')",
        (project_row["id"],),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute(
            "INSERT INTO comms_log (project_id, body, external_source, external_id) "
            "VALUES (%s, 'hi again', 'conn1', 'msg-1')",
            (project_row["id"],),
        )


def test_projects_operating_mode_defaults_to_autonomous_and_check_enforced(pg_conn, org_id):
    project_row = pg_conn.execute(
        "INSERT INTO projects (org_id) VALUES (%s) RETURNING id, operating_mode", (org_id,)
    ).fetchone()
    assert project_row["operating_mode"] == "autonomous"

    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "UPDATE projects SET operating_mode = 'bogus_mode' WHERE id = %s", (project_row["id"],)
        )


def test_projects_comms_default_audience_check_enforced(pg_conn, org_id):
    project_row = pg_conn.execute(
        "INSERT INTO projects (org_id) VALUES (%s) RETURNING id", (org_id,)
    ).fetchone()

    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "UPDATE projects SET comms_default_audience = 'bogus_audience' WHERE id = %s",
            (project_row["id"],),
        )


def test_comms_drafts_approval_status_check_enforced(pg_conn, org_id):
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO comms_drafts (org_id, audience, draft_text, approval_status) "
            "VALUES (%s, 'internal_team', 'x', 'bogus_status')",
            (org_id,),
        )


def test_comms_drafts_approval_status_accepts_rejected(pg_conn, org_id):
    row = pg_conn.execute(
        "INSERT INTO comms_drafts (org_id, audience, draft_text, approval_status, rejected_reason) "
        "VALUES (%s, 'internal_team', 'x', 'rejected', 'not accurate') RETURNING id",
        (org_id,),
    ).fetchone()
    assert row is not None


def test_users_email_unique_index_is_case_insensitive(pg_conn):
    pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('Alice@Example.com', 'x')"
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute(
            "INSERT INTO users (email, password_hash) VALUES ('alice@example.com', 'y')"
        )


def test_user_orgs_composite_pk_prevents_duplicate_grant(pg_conn, org_id):
    user_row = pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('bob@example.com', 'x') RETURNING id"
    ).fetchone()
    pg_conn.execute(
        "INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (user_row["id"], org_id)
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute(
            "INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (user_row["id"], org_id)
        )


def test_user_orgs_role_columns_have_the_right_defaults(pg_conn, org_id):
    user_row = pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('owner-default@example.com', 'x') RETURNING id"
    ).fetchone()
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (user_row["id"], org_id))
    row = pg_conn.execute(
        "SELECT is_owner, can_access_portfolio, can_access_projects FROM user_orgs "
        "WHERE user_id = %s AND org_id = %s", (user_row["id"], org_id),
    ).fetchone()
    # is_owner defaults false (a fresh grant is a plain Member until promoted), but the two area
    # toggles default TRUE -- upgrading an existing membership must never silently lock anyone out.
    assert row["is_owner"] is False
    assert row["can_access_portfolio"] is True
    assert row["can_access_projects"] is True


def _seed_project_and_task(conn, org_id):
    project_row = conn.execute(
        "INSERT INTO projects (org_id) VALUES (%s) RETURNING id", (org_id,)
    ).fetchone()
    task_row = conn.execute(
        "INSERT INTO tasks (project_id, title) VALUES (%s, 'T1') RETURNING id",
        (project_row["id"],),
    ).fetchone()
    return str(project_row["id"]), str(task_row["id"])


def test_task_update_log_field_check_enforced(pg_conn, org_id):
    project_id, task_id = _seed_project_and_task(pg_conn, org_id)
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO task_update_log (project_id, task_id, field, rationale) "
            "VALUES (%s, %s, 'bogus_field', 'r')",
            (project_id, task_id),
        )


def test_task_update_log_status_check_enforced(pg_conn, org_id):
    project_id, task_id = _seed_project_and_task(pg_conn, org_id)
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO task_update_log (project_id, task_id, field, rationale, status) "
            "VALUES (%s, %s, 'status', 'r', 'bogus_status')",
            (project_id, task_id),
        )


def test_task_update_log_pending_unique_index_enforced(pg_conn, org_id):
    project_id, task_id = _seed_project_and_task(pg_conn, org_id)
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


def _seed_project_and_milestone(conn, org_id):
    project_row = conn.execute(
        "INSERT INTO projects (org_id) VALUES (%s) RETURNING id", (org_id,)
    ).fetchone()
    milestone_row = conn.execute(
        "INSERT INTO project_milestones (project_id, name) VALUES (%s, 'Launch') RETURNING id",
        (project_row["id"],),
    ).fetchone()
    return str(project_row["id"]), str(milestone_row["id"])


def test_notifications_kind_check_enforced(pg_conn, org_id):
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO notifications (org_id, kind, title, body) "
            "VALUES (%s, 'bogus_kind', 't', 'b')",
            (org_id,),
        )


def test_notifications_status_check_enforced(pg_conn, org_id):
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO notifications (org_id, kind, title, body, status) "
            "VALUES (%s, 'digest', 't', 'b', 'bogus_status')",
            (org_id,),
        )


def test_notifications_active_milestone_alert_unique_index_enforced(pg_conn, org_id):
    project_id, milestone_id = _seed_project_and_milestone(pg_conn, org_id)
    pg_conn.execute(
        "INSERT INTO notifications (org_id, project_id, milestone_id, kind, title, body) "
        "VALUES (%s, %s, %s, 'milestone_stress', 't1', 'b1')",
        (org_id, project_id, milestone_id),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute(
            "INSERT INTO notifications (org_id, project_id, milestone_id, kind, title, body) "
            "VALUES (%s, %s, %s, 'milestone_stress', 't2', 'b2')",
            (org_id, project_id, milestone_id),
        )


def test_milestone_change_requests_change_type_check_enforced(pg_conn, org_id):
    project_id, milestone_id = _seed_project_and_milestone(pg_conn, org_id)
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO milestone_change_requests (project_id, milestone_id, change_type, "
            "proposed_data, rationale) VALUES (%s, %s, 'bogus_type', '{}', 'r')",
            (project_id, milestone_id),
        )


def test_milestone_change_requests_status_check_enforced(pg_conn, org_id):
    project_id, milestone_id = _seed_project_and_milestone(pg_conn, org_id)
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO milestone_change_requests (project_id, milestone_id, change_type, "
            "proposed_data, rationale, status) VALUES (%s, %s, 'new_item', '{}', 'r', 'bogus_status')",
            (project_id, milestone_id),
        )


def test_milestone_change_requests_pending_unique_index_enforced(pg_conn, org_id):
    project_id, milestone_id = _seed_project_and_milestone(pg_conn, org_id)
    backlog_item_row = pg_conn.execute(
        "INSERT INTO backlog_items (project_id, title, description, type, scope_fit, "
        "scope_fit_reasoning, status) VALUES (%s, 'Item', 'desc', 'story', "
        "'confirmed_in_scope', 'reason', 'backlog') RETURNING id",
        (project_id,),
    ).fetchone()
    backlog_item_id = str(backlog_item_row["id"])
    pg_conn.execute(
        "INSERT INTO milestone_change_requests (project_id, milestone_id, backlog_item_id, "
        "change_type, proposed_data, rationale) VALUES (%s, %s, %s, 'update', '{}', 'r1')",
        (project_id, milestone_id, backlog_item_id),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute(
            "INSERT INTO milestone_change_requests (project_id, milestone_id, backlog_item_id, "
            "change_type, proposed_data, rationale) VALUES (%s, %s, %s, 'update', '{}', 'r2')",
            (project_id, milestone_id, backlog_item_id),
        )


def _seed_project_only(conn, org_id):
    row = conn.execute("INSERT INTO projects (org_id) VALUES (%s) RETURNING id", (org_id,)).fetchone()
    return str(row["id"])


def test_resource_allocations_hours_per_week_check_enforced(pg_conn, org_id):
    project_id = _seed_project_only(pg_conn, org_id)
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO resource_allocations (project_id, person_name, hours_per_week, start_date) "
            "VALUES (%s, 'Jane Doe', 0, current_date)",
            (project_id,),
        )


def test_time_entries_hours_check_enforced(pg_conn, org_id):
    project_id = _seed_project_only(pg_conn, org_id)
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO time_entries (project_id, person_name, hours, entry_date) "
            "VALUES (%s, 'Jane Doe', -1, current_date)",
            (project_id,),
        )


def test_expense_entries_amount_check_enforced(pg_conn, org_id):
    project_id = _seed_project_only(pg_conn, org_id)
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO expense_entries (project_id, description, amount, entry_date) "
            "VALUES (%s, 'Vendor invoice', -1, current_date)",
            (project_id,),
        )


def test_metric_definitions_direction_check_enforced(pg_conn, org_id):
    project_id = _seed_project_only(pg_conn, org_id)
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO metric_definitions (project_id, name, direction) "
            "VALUES (%s, 'Velocity', 'bogus_direction')",
            (project_id,),
        )


def test_projects_budget_amount_column_exists(pg_conn, org_id):
    project_id = _seed_project_only(pg_conn, org_id)
    pg_conn.execute("UPDATE projects SET budget_amount = 5000 WHERE id = %s", (project_id,))
    row = pg_conn.execute(
        "SELECT budget_amount FROM projects WHERE id = %s", (project_id,)
    ).fetchone()
    assert float(row["budget_amount"]) == 5000


def test_orgs_stripe_customer_id_unique_index_enforced(pg_conn):
    row1 = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Org A') RETURNING id").fetchone()
    row2 = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Org B') RETURNING id").fetchone()
    pg_conn.execute(
        "UPDATE orgs SET stripe_customer_id = 'cus_shared' WHERE id = %s", (row1["id"],)
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute(
            "UPDATE orgs SET stripe_customer_id = 'cus_shared' WHERE id = %s", (row2["id"],)
        )


def test_orgs_stripe_customer_id_allows_multiple_nulls(pg_conn):
    row1 = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Org A') RETURNING id").fetchone()
    row2 = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Org B') RETURNING id").fetchone()
    assert row1["id"] != row2["id"]  # both have NULL stripe_customer_id by default -- no conflict


def test_orgs_is_pilot_defaults_to_false(pg_conn):
    row = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Pilot Check') RETURNING is_pilot").fetchone()
    assert row["is_pilot"] is False


def test_users_mascot_skin_tone_defaults_to_null(pg_conn):
    row = pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('skin-tone-check@example.com', 'x') "
        "RETURNING mascot_skin_tone"
    ).fetchone()
    assert row["mascot_skin_tone"] is None


def test_users_is_operator_defaults_to_false(pg_conn):
    row = pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('op-check@example.com', 'x') "
        "RETURNING is_operator"
    ).fetchone()
    assert row["is_operator"] is False


def test_page_feedback_status_check_enforced(pg_conn):
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO page_feedback (user_email, page_path, message, status) "
            "VALUES ('a@example.com', '/orgs', 'hi', 'bogus_status')"
        )


def test_page_feedback_survives_user_deletion(pg_conn):
    user_row = pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('feedback-user@example.com', 'x') "
        "RETURNING id"
    ).fetchone()
    feedback_row = pg_conn.execute(
        "INSERT INTO page_feedback (user_id, user_email, page_path, message) "
        "VALUES (%s, 'feedback-user@example.com', '/orgs', 'hi') RETURNING id",
        (user_row["id"],),
    ).fetchone()
    pg_conn.execute("DELETE FROM users WHERE id = %s", (user_row["id"],))
    row = pg_conn.execute(
        "SELECT user_id, user_email FROM page_feedback WHERE id = %s", (feedback_row["id"],)
    ).fetchone()
    assert row["user_id"] is None


def test_org_connectors_signal_category_allows_null_project_id(pg_conn, org_id):
    row = pg_conn.execute(
        "INSERT INTO org_connectors (org_id, project_id, connector_type, category) "
        "VALUES (%s, NULL, 'slack_signal', 'signal') RETURNING id"
    , (org_id,)).fetchone()
    assert row["id"] is not None


def test_org_connectors_ppm_category_requires_project_id(pg_conn, org_id):
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO org_connectors (org_id, project_id, connector_type, category) "
            "VALUES (%s, NULL, 'fake_ppm', 'ppm')",
            (org_id,),
        )


def test_org_connectors_signal_category_rejects_a_project_id(pg_conn, org_id):
    project_id = _seed_project_only(pg_conn, org_id)
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO org_connectors (org_id, project_id, connector_type, category) "
            "VALUES (%s, %s, 'slack_signal', 'signal')",
            (org_id, project_id),
        )


def test_org_connectors_category_check_still_rejects_unknown_category(pg_conn, org_id):
    project_id = _seed_project_only(pg_conn, org_id)
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO org_connectors (org_id, project_id, connector_type, category) "
            "VALUES (%s, %s, 'fake_ppm', 'bogus')",
            (org_id, project_id),
        )


def test_oauth_states_accepts_null_project_id(pg_conn, org_id):
    user_row = pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('oauth-null-project@example.com', 'x') RETURNING id"
    ).fetchone()
    row = pg_conn.execute(
        "INSERT INTO oauth_states (token, provider, org_id, project_id, user_id, expires_at) "
        "VALUES ('tok-null-proj', 'slack', %s, NULL, %s, now() + interval '10 minutes') RETURNING token",
        (org_id, user_row["id"]),
    ).fetchone()
    assert row["token"] == "tok-null-proj"


def test_inbox_messages_external_identity_unique_index_enforced(pg_conn, org_id):
    pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, body, external_id, external_source) "
        "VALUES (%s, 'slack_signal', 'hi', 'M-1', 'conn-1')", (org_id,),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute(
            "INSERT INTO inbox_messages (org_id, source, body, external_id, external_source) "
            "VALUES (%s, 'slack_signal', 'hi again', 'M-1', 'conn-1')", (org_id,),
        )


def test_inbox_messages_allows_multiple_null_external_ids(pg_conn, org_id):
    pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, body) VALUES (%s, 'manual', 'hi')", (org_id,),
    )
    pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, body) VALUES (%s, 'manual', 'hi again')", (org_id,),
    )  # no UniqueViolation -- both external_id IS NULL, excluded from the partial index


def test_oauth_states_accepts_null_org_id(pg_conn):
    """A personal calendar connection (Phase 53) has no org/project scope at all -- mirrors
    test_oauth_states_accepts_null_project_id's exact shape, one column over."""
    user_row = pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('oauth-null-org@example.com', 'x') RETURNING id"
    ).fetchone()
    row = pg_conn.execute(
        "INSERT INTO oauth_states (token, provider, org_id, project_id, user_id, expires_at) "
        "VALUES ('tok-null-org', 'calendar_google', NULL, NULL, %s, now() + interval '10 minutes') "
        "RETURNING token",
        (user_row["id"],),
    ).fetchone()
    assert row["token"] == "tok-null-org"


def _seed_calendar_user(conn, email="calendar-user@example.com"):
    row = conn.execute(
        "INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)
    ).fetchone()
    return row["id"]


def test_user_calendar_connections_provider_check_rejects_unknown_provider(pg_conn):
    user_id = _seed_calendar_user(pg_conn)
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO user_calendar_connections (user_id, provider, access_token) "
            "VALUES (%s, 'bogus', 'tok')",
            (user_id,),
        )


def test_user_calendar_connections_one_row_per_user_per_provider(pg_conn):
    user_id = _seed_calendar_user(pg_conn)
    pg_conn.execute(
        "INSERT INTO user_calendar_connections (user_id, provider, access_token) VALUES (%s, 'google', 'tok-1')",
        (user_id,),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute(
            "INSERT INTO user_calendar_connections (user_id, provider, access_token) VALUES (%s, 'google', 'tok-2')",
            (user_id,),
        )


def test_user_calendar_connections_same_user_can_connect_both_providers(pg_conn):
    user_id = _seed_calendar_user(pg_conn)
    pg_conn.execute(
        "INSERT INTO user_calendar_connections (user_id, provider, access_token) VALUES (%s, 'google', 'tok-1')",
        (user_id,),
    )
    row = pg_conn.execute(
        "INSERT INTO user_calendar_connections (user_id, provider, access_token) "
        "VALUES (%s, 'microsoft', 'tok-2') RETURNING id",
        (user_id,),
    ).fetchone()
    assert row["id"] is not None


def test_milestone_calendar_events_one_row_per_milestone_per_connection(pg_conn, org_id):
    project_id = _seed_project_only(pg_conn, org_id)
    milestone_row = pg_conn.execute(
        "INSERT INTO project_milestones (project_id, name) VALUES (%s, 'Launch') RETURNING id",
        (project_id,),
    ).fetchone()
    user_id = _seed_calendar_user(pg_conn, email="milestone-calendar@example.com")
    connection_row = pg_conn.execute(
        "INSERT INTO user_calendar_connections (user_id, provider, access_token) VALUES (%s, 'google', 'tok') RETURNING id",
        (user_id,),
    ).fetchone()

    pg_conn.execute(
        "INSERT INTO milestone_calendar_events (milestone_id, user_calendar_connection_id, external_event_id) "
        "VALUES (%s, %s, 'evt-1')",
        (milestone_row["id"], connection_row["id"]),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute(
            "INSERT INTO milestone_calendar_events (milestone_id, user_calendar_connection_id, external_event_id) "
            "VALUES (%s, %s, 'evt-2')",
            (milestone_row["id"], connection_row["id"]),
        )


def test_user_email_connections_provider_check_rejects_unknown_provider(pg_conn):
    user_id = _seed_calendar_user(pg_conn, email="email-user-1@example.com")
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO user_email_connections (user_id, provider, access_token) "
            "VALUES (%s, 'bogus', 'tok')",
            (user_id,),
        )


def test_user_email_connections_one_row_per_user_per_provider(pg_conn):
    user_id = _seed_calendar_user(pg_conn, email="email-user-2@example.com")
    pg_conn.execute(
        "INSERT INTO user_email_connections (user_id, provider, access_token) VALUES (%s, 'google', 'tok-1')",
        (user_id,),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute(
            "INSERT INTO user_email_connections (user_id, provider, access_token) VALUES (%s, 'google', 'tok-2')",
            (user_id,),
        )


def test_user_email_connections_same_user_can_connect_both_providers(pg_conn):
    user_id = _seed_calendar_user(pg_conn, email="email-user-3@example.com")
    pg_conn.execute(
        "INSERT INTO user_email_connections (user_id, provider, access_token) VALUES (%s, 'google', 'tok-1')",
        (user_id,),
    )
    row = pg_conn.execute(
        "INSERT INTO user_email_connections (user_id, provider, access_token) "
        "VALUES (%s, 'microsoft', 'tok-2') RETURNING id",
        (user_id,),
    ).fetchone()
    assert row["id"] is not None


def test_user_docs_connections_provider_check_rejects_unknown_provider(pg_conn):
    user_id = _seed_calendar_user(pg_conn, email="docs-user-1@example.com")
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO user_docs_connections (user_id, provider, access_token) "
            "VALUES (%s, 'bogus', 'tok')",
            (user_id,),
        )


def test_user_docs_connections_one_row_per_user_per_provider(pg_conn):
    user_id = _seed_calendar_user(pg_conn, email="docs-user-2@example.com")
    pg_conn.execute(
        "INSERT INTO user_docs_connections (user_id, provider, access_token) VALUES (%s, 'google', 'tok-1')",
        (user_id,),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute(
            "INSERT INTO user_docs_connections (user_id, provider, access_token) VALUES (%s, 'google', 'tok-2')",
            (user_id,),
        )


def test_doc_exports_source_type_check_rejects_unknown_value(pg_conn):
    user_id = _seed_calendar_user(pg_conn, email="docs-user-3@example.com")
    connection_row = pg_conn.execute(
        "INSERT INTO user_docs_connections (user_id, provider, access_token) VALUES (%s, 'google', 'tok') RETURNING id",
        (user_id,),
    ).fetchone()
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO doc_exports (user_docs_connection_id, source_type, source_id, external_file_id) "
            "VALUES (%s, 'bogus', 'sid-1', 'file-1')",
            (connection_row["id"],),
        )


def test_doc_exports_one_row_per_connection_source_type_source_id(pg_conn):
    user_id = _seed_calendar_user(pg_conn, email="docs-user-4@example.com")
    connection_row = pg_conn.execute(
        "INSERT INTO user_docs_connections (user_id, provider, access_token) VALUES (%s, 'google', 'tok') RETURNING id",
        (user_id,),
    ).fetchone()
    pg_conn.execute(
        "INSERT INTO doc_exports (user_docs_connection_id, source_type, source_id, external_file_id) "
        "VALUES (%s, 'portfolio', 'org-1', 'file-1')",
        (connection_row["id"],),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute(
            "INSERT INTO doc_exports (user_docs_connection_id, source_type, source_id, external_file_id) "
            "VALUES (%s, 'portfolio', 'org-1', 'file-2')",
            (connection_row["id"],),
        )


def test_intake_sessions_quick_replies_defaults_to_empty_array(pg_conn, org_id):
    project_row = pg_conn.execute(
        "INSERT INTO projects (org_id) VALUES (%s) RETURNING id", (org_id,)
    ).fetchone()
    row = pg_conn.execute(
        "INSERT INTO intake_sessions (project_id, org_id) VALUES (%s, %s) RETURNING quick_replies",
        (project_row["id"], org_id),
    ).fetchone()
    assert row["quick_replies"] == []


def test_users_role_category_check_enforced(pg_conn):
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO users (email, password_hash, role_category) "
            "VALUES ('bogus-role@example.com', 'x', 'bogus_role')"
        )


def test_users_role_category_allows_null_and_each_valid_value(pg_conn):
    for i, value in enumerate(
        ["ceo_founder", "svp_vp", "portfolio_manager", "project_manager", "team_member", "other", "skipped"]
    ):
        row = pg_conn.execute(
            "INSERT INTO users (email, password_hash, role_category) VALUES (%s, 'x', %s) RETURNING role_category",
            (f"role-check-{i}@example.com", value),
        ).fetchone()
        assert row["role_category"] == value


def test_users_total_points_defaults_to_zero(pg_conn):
    row = pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('points-default@example.com', 'x') RETURNING total_points"
    ).fetchone()
    assert row["total_points"] == 0


def test_user_level_themes_unlocked_defaults_to_false(pg_conn):
    row = pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('quest-default@example.com', 'x') RETURNING id"
    ).fetchone()
    theme_row = pg_conn.execute(
        "INSERT INTO user_level_themes (user_id, level, theme_key) VALUES (%s, 2, 'arcade') RETURNING unlocked, unlocked_at",
        (row["id"],),
    ).fetchone()
    assert theme_row["unlocked"] is False
    assert theme_row["unlocked_at"] is None


def _seed_org_project_user(conn, org_id):
    project_row = conn.execute(
        "INSERT INTO projects (org_id) VALUES (%s) RETURNING id", (org_id,)
    ).fetchone()
    user_row = conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('import-check@example.com', 'x') RETURNING id"
    ).fetchone()
    return str(project_row["id"]), str(user_row["id"])


def test_project_import_uploads_mode_check_enforced(pg_conn, org_id):
    _, user_id = _seed_org_project_user(pg_conn, org_id)
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO project_import_uploads (org_id, uploaded_by, mode, filename, headers, raw_rows) "
            "VALUES (%s, %s, 'bogus_mode', 'f.csv', '[]', '[]')",
            (org_id, user_id),
        )


def test_project_import_uploads_accepts_agile_and_waterfall(pg_conn, org_id):
    _, user_id = _seed_org_project_user(pg_conn, org_id)
    for mode in ("agile", "waterfall"):
        row = pg_conn.execute(
            "INSERT INTO project_import_uploads (org_id, uploaded_by, mode, filename, headers, raw_rows) "
            "VALUES (%s, %s, %s, 'f.csv', '[]', '[]') RETURNING mode",
            (org_id, user_id, mode),
        ).fetchone()
        assert row["mode"] == mode


def test_project_imports_mode_check_enforced(pg_conn, org_id):
    project_id, _ = _seed_org_project_user(pg_conn, org_id)
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO project_imports (project_id, org_id, mode) VALUES (%s, %s, 'bogus_mode')",
            (project_id, org_id),
        )


def test_project_imports_one_row_per_project(pg_conn, org_id):
    project_id, _ = _seed_org_project_user(pg_conn, org_id)
    pg_conn.execute(
        "INSERT INTO project_imports (project_id, org_id, mode) VALUES (%s, %s, 'agile')",
        (project_id, org_id),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute(
            "INSERT INTO project_imports (project_id, org_id, mode) VALUES (%s, %s, 'agile')",
            (project_id, org_id),
        )


def test_backlog_items_external_identity_unique_index_enforced(pg_conn, org_id):
    project_id, _ = _seed_org_project_user(pg_conn, org_id)
    pg_conn.execute(
        "INSERT INTO backlog_items (project_id, title, external_id, external_source) "
        "VALUES (%s, 'Item 1', 'ROW-1', 'csv_import')",
        (project_id,),
    )
    # A NULL external_id never collides, matching every other external-identity uidx in this app.
    pg_conn.execute(
        "INSERT INTO backlog_items (project_id, title) VALUES (%s, 'Manual item')",
        (project_id,),
    )
    pg_conn.execute(
        "INSERT INTO backlog_items (project_id, title) VALUES (%s, 'Manual item 2')",
        (project_id,),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute(
            "INSERT INTO backlog_items (project_id, title, external_id, external_source) "
            "VALUES (%s, 'Item 1 dup', 'ROW-1', 'csv_import')",
            (project_id,),
        )


def test_project_groups_name_unique_per_org_case_insensitive(pg_conn, org_id):
    pg_conn.execute("INSERT INTO project_groups (org_id, name) VALUES (%s, 'Marketing')", (org_id,))
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg_conn.execute("INSERT INTO project_groups (org_id, name) VALUES (%s, 'marketing')", (org_id,))


def test_project_groups_same_name_allowed_in_different_orgs(pg_conn, org_id):
    other_org_id = pg_conn.execute(
        "INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id"
    ).fetchone()["id"]
    pg_conn.execute("INSERT INTO project_groups (org_id, name) VALUES (%s, 'Marketing')", (org_id,))
    # No exception -- the uniqueness is scoped per org, not global.
    pg_conn.execute("INSERT INTO project_groups (org_id, name) VALUES (%s, 'Marketing')", (other_org_id,))


def test_project_group_memberships_allow_a_project_in_multiple_groups(pg_conn, org_id):
    project_id, _ = _seed_org_project_user(pg_conn, org_id)
    group_a = pg_conn.execute(
        "INSERT INTO project_groups (org_id, name) VALUES (%s, 'Group A') RETURNING id", (org_id,)
    ).fetchone()["id"]
    group_b = pg_conn.execute(
        "INSERT INTO project_groups (org_id, name) VALUES (%s, 'Group B') RETURNING id", (org_id,)
    ).fetchone()["id"]
    pg_conn.execute(
        "INSERT INTO project_group_memberships (project_id, group_id) VALUES (%s, %s), (%s, %s)",
        (project_id, group_a, project_id, group_b),
    )
    count = pg_conn.execute(
        "SELECT count(*) AS n FROM project_group_memberships WHERE project_id = %s", (project_id,)
    ).fetchone()["n"]
    assert count == 2


def test_orgs_get_a_timezone_and_an_automation_switch(pg_conn, org_id):
    row = pg_conn.execute("SELECT timezone, automation_enabled FROM orgs WHERE id = %s", (org_id,)).fetchone()

    assert (row["timezone"], row["automation_enabled"]) == ("UTC", True)


def test_inbox_messages_start_with_no_failed_scan_attempts(pg_conn, org_id):
    row = pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, body) VALUES (%s, 'email', 'x') RETURNING scan_attempts", (org_id,)
    ).fetchone()

    assert row["scan_attempts"] == 0


def test_notifications_accept_a_connection_reauth_kind_and_reject_unknown_kinds(pg_conn, org_id):
    pg_conn.execute(
        "INSERT INTO notifications (org_id, kind, title, body) VALUES (%s, 'connection_reauth', 't', 'b')", (org_id,)
    )
    with pytest.raises(psycopg.errors.CheckViolation):
        with pg_conn.transaction():
            pg_conn.execute(
                "INSERT INTO notifications (org_id, kind, title, body) VALUES (%s, 'not_a_kind', 't', 'b')", (org_id,)
            )


def test_only_one_live_reauth_notice_per_connection(pg_conn, org_id):
    connection_id = "11111111-1111-1111-1111-111111111111"
    insert = (
        "INSERT INTO notifications (org_id, connection_id, kind, title, body) "
        "VALUES (%s, %s, 'connection_reauth', 't', 'b')"
    )
    pg_conn.execute(insert, (org_id, connection_id))

    with pytest.raises(psycopg.errors.UniqueViolation):
        with pg_conn.transaction():
            pg_conn.execute(insert, (org_id, connection_id))
    pg_conn.execute("UPDATE notifications SET status = 'dismissed' WHERE connection_id = %s", (connection_id,))
    pg_conn.execute(insert, (org_id, connection_id))  # a dismissed notice frees the slot
