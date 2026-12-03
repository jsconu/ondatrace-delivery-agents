from tests.fixtures.portfolio_fixtures import seed_project


def _seed_backlog_item(conn, project_id, title, item_type="story", scope_fit="confirmed_in_scope",
                        priority_rank=None, priority_score=None, customer_facing=False):
    row = conn.execute(
        "INSERT INTO backlog_items (project_id, title, description, type, scope_fit, "
        "scope_fit_reasoning, status, priority_rank, priority_score, customer_facing) "
        "VALUES (%s, %s, 'd', %s, %s, 'r', 'backlog', %s, %s, %s) RETURNING id",
        (project_id, title, item_type, scope_fit, priority_rank, priority_score, customer_facing),
    ).fetchone()
    return str(row["id"])


def test_backlog_view_shows_items_and_customer_facing_tag(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    _seed_backlog_item(pg_conn, project_id, "Customer-visible story", item_type="story",
                        priority_rank=1, priority_score=1.5, customer_facing=True)
    _seed_backlog_item(pg_conn, project_id, "Internal epic", item_type="epic",
                        priority_rank=2, priority_score=0.8, customer_facing=False)

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/backlog")
    assert resp.status_code == 200
    assert "Customer-visible story" in resp.text
    assert "Internal epic" in resp.text
    assert "badge-story" in resp.text
    assert "badge-epic" in resp.text
    assert "badge-confirmed_in_scope" in resp.text
    assert resp.text.count("customer-facing-tag") == 1


def test_backlog_view_shows_open_scope_decision(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    item_id = _seed_backlog_item(pg_conn, project_id, "Ambiguous request", scope_fit="needs_stakeholder_decision")
    pg_conn.execute(
        "INSERT INTO scope_decisions_queue (project_id, backlog_item_id, reasoning, status) "
        "VALUES (%s, %s, 'Not clearly in scope_in', 'open')",
        (project_id, item_id),
    )

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/backlog")
    assert resp.status_code == 200
    assert "Ambiguous request" in resp.text
    assert "Not clearly in scope_in" in resp.text


def test_backlog_view_empty_state(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/backlog")
    assert resp.status_code == 200
    assert "No backlog items for this project yet." in resp.text
    assert "No open scope decisions for this project." in resp.text


def test_backlog_view_bogus_project_id_404(client, org_id):
    resp = client.get(f"/orgs/{org_id}/projects/00000000-0000-0000-0000-000000000000/backlog")
    assert resp.status_code == 404


def test_backlog_view_project_from_other_org_404(client, pg_conn, org_id):
    other_org_row = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()
    other_org_id = str(other_org_row["id"])
    other_project_id = seed_project(pg_conn, other_org_id, "Someone Else's Project")

    resp = client.get(f"/orgs/{org_id}/projects/{other_project_id}/backlog")
    assert resp.status_code == 404


def test_backlog_view_shows_accept_form_for_unaccepted_epic(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    _seed_backlog_item(pg_conn, project_id, "Epic A", item_type="epic")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/backlog")
    assert resp.status_code == 200
    assert f'/orgs/{org_id}/projects/{project_id}/backlog/' in resp.text
    assert "/accept" in resp.text


def test_accept_deliverable_route_persists_and_redirects(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    epic_id = _seed_backlog_item(pg_conn, project_id, "Epic A", item_type="epic")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/backlog/{epic_id}/accept",
        data={"accepted_by": "Jane Doe"},
    )
    assert resp.status_code == 200  # follows the redirect
    assert "Accepted by Jane Doe" in resp.text

    row = pg_conn.execute(
        "SELECT accepted_by FROM backlog_items WHERE id = %s", (epic_id,)
    ).fetchone()
    assert row["accepted_by"] == "Jane Doe"


def test_accept_deliverable_route_redirects_with_confetti_trigger(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    epic_id = _seed_backlog_item(pg_conn, project_id, "Epic A", item_type="epic")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/backlog/{epic_id}/accept",
        data={"accepted_by": "Jane Doe"}, follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/orgs/{org_id}/projects/{project_id}/backlog?deliverable_accepted=1"


def test_accept_deliverable_route_rejects_non_epic(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    story_id = _seed_backlog_item(pg_conn, project_id, "Story A", item_type="story")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/backlog/{story_id}/accept",
        data={"accepted_by": "Jane Doe"},
    )
    assert resp.status_code == 200
    assert "flash-error" in resp.text


def test_create_backlog_item_via_form_persists(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/backlog/items",
        data={
            "title": "Manually added task", "item_type": "task",
            "scope_fit": "confirmed_in_scope", "effort_estimate": "S",
            "customer_facing": "true",
        },
    )
    assert resp.status_code == 200  # follows the redirect back to the backlog page
    assert "Manually added task" in resp.text
    assert resp.text.count("customer-facing-tag") == 1

    row = pg_conn.execute(
        "SELECT type, scope_fit, effort_estimate, customer_facing, priority_rank, priority_score "
        "FROM backlog_items WHERE title = %s", ("Manually added task",),
    ).fetchone()
    assert row["type"] == "task"
    assert row["scope_fit"] == "confirmed_in_scope"
    assert row["effort_estimate"] == "S"
    assert row["customer_facing"] is True
    # A manually-created item hasn't been through a real grooming pass yet.
    assert row["priority_rank"] is None
    assert row["priority_score"] is None


def test_create_backlog_item_without_checking_customer_facing_defaults_false(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/backlog/items",
        data={"title": "Unchecked box item", "item_type": "story", "scope_fit": "confirmed_in_scope"},
    )
    assert resp.status_code == 200

    row = pg_conn.execute(
        "SELECT customer_facing FROM backlog_items WHERE title = %s", ("Unchecked box item",),
    ).fetchone()
    assert row["customer_facing"] is False
