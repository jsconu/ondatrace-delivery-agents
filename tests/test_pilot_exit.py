from pmo_agents.pilot_exit import delete_org, export_org
from pmo_agents.state_change_proposals import create_state_change_proposal


def _org_with_data(conn, name="Acme Pilot"):
    org_id = str(conn.execute("INSERT INTO orgs (name, is_pilot) VALUES (%s, true) RETURNING id", (name,)).fetchone()["id"])
    project = str(conn.execute(
        "INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'Portal', 'finalized') RETURNING id", (org_id,),
    ).fetchone()["id"])
    conn.execute("INSERT INTO tasks (project_id, title) VALUES (%s, 'Build login')", (project,))
    user = str(conn.execute(
        "INSERT INTO users (email, password_hash) VALUES (%s, 'pbkdf2$secret') RETURNING id", (f"lead@{name[:4].lower()}.example",),
    ).fetchone()["id"])
    conn.execute("INSERT INTO user_orgs (user_id, org_id, is_owner) VALUES (%s, %s, true)", (user, org_id))
    conn.execute(
        "INSERT INTO user_email_connections (user_id, provider, access_token) VALUES (%s, 'google', 'SECRET-TOKEN')", (user,),
    )
    conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body) VALUES (%s, 'slack', 'ana', 'Launch slips a week.')",
        (org_id,),
    )
    create_state_change_proposal(
        conn, org_id=org_id, project_id=project, target_type="project", field_name="target_completion_date",
        proposed_value="2026-12-01", rationale="Slack said so.", evidence_refs=[],
    )
    return org_id, user


def test_export_has_the_orgs_data_but_no_secrets(pg_conn):
    org_id, _ = _org_with_data(pg_conn)
    data = export_org(pg_conn, org_id)
    assert data["organization"]["name"] == "Acme Pilot"
    assert [m["email"] for m in data["members"]] == ["lead@acme.example"]
    assert {"projects", "tasks", "inbox_messages", "state_change_proposals"} <= set(data["tables"])
    text = str(data)
    assert "SECRET-TOKEN" not in text and "pbkdf2$secret" not in text


def test_delete_removes_everything_and_members_with_no_other_org(pg_conn):
    org_id, user = _org_with_data(pg_conn)
    other_org, _ = _org_with_data(pg_conn, name="Beta Pilot")
    shared = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('both@example.com', 'x') RETURNING id").fetchone()["id"])
    for o in (org_id, other_org):
        pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (shared, o))

    result = delete_org(pg_conn, org_id)

    assert result["left_over"] == {}
    assert result["deleted_users"] == ["lead@acme.example"]
    assert pg_conn.execute("SELECT count(*) AS n FROM users WHERE id = %s", (shared,)).fetchone()["n"] == 1
    assert pg_conn.execute("SELECT count(*) AS n FROM user_email_connections WHERE user_id = %s", (user,)).fetchone()["n"] == 0
    assert pg_conn.execute("SELECT count(*) AS n FROM projects WHERE org_id = %s", (other_org,)).fetchone()["n"] == 1
