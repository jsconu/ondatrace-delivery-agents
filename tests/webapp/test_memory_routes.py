from urllib.parse import unquote

from pmo_agents import memory


def _other_org(conn) -> str:
    return str(conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()["id"])


def _status(conn, memory_id) -> str:
    return conn.execute("SELECT status FROM agent_memories WHERE id = %s", (memory_id,)).fetchone()["status"]


def test_the_page_lists_proposed_and_active_memories_separately(client, pg_conn, org_id):
    memory.remember(pg_conn, org_id, kind="lesson", content="Sign vendor contracts early.", source="retrospective")
    memory.remember(pg_conn, org_id, kind="fact", content="Budgets freeze in December.", source="manual")

    resp = client.get(f"/orgs/{org_id}/memory")

    assert resp.status_code == 200
    waiting, active = resp.text.split("Active memories", 1)
    assert "Sign vendor contracts early." in waiting
    assert "Budgets freeze in December." in active


def test_adding_a_memory_stores_it_active_with_its_tags(client, pg_conn, org_id, test_user):
    resp = client.post(
        f"/orgs/{org_id}/memory",
        data={"kind": "fact", "content": "Budgets freeze in December.", "tags": "finance, budget"},
        follow_redirects=False,
    )

    assert resp.status_code == 303 and resp.headers["location"] == f"/orgs/{org_id}/memory"
    row = pg_conn.execute("SELECT * FROM agent_memories WHERE org_id = %s", (org_id,)).fetchone()
    assert row["status"] == "active" and row["source"] == "manual"
    assert row["tags"] == ["budget", "finance"]
    assert str(row["created_by"]) == str(test_user["id"])


def test_adding_an_invalid_memory_shows_an_error_and_stores_nothing(client, pg_conn, org_id):
    resp = client.post(f"/orgs/{org_id}/memory", data={"kind": "opinion", "content": "x"}, follow_redirects=False)

    assert "unknown memory kind" in unquote(resp.headers["location"])
    assert pg_conn.execute("SELECT count(*) AS n FROM agent_memories WHERE org_id = %s", (org_id,)).fetchone()["n"] == 0


def test_approving_and_dismissing_a_proposal(client, pg_conn, org_id):
    keep = memory.remember(pg_conn, org_id, kind="lesson", content="Keep me.", source="retrospective")
    drop = memory.remember(pg_conn, org_id, kind="lesson", content="Drop me.", source="retrospective")

    client.post(f"/orgs/{org_id}/memory/{keep}/approve")
    client.post(f"/orgs/{org_id}/memory/{drop}/archive")

    assert _status(pg_conn, keep) == "active"
    assert _status(pg_conn, drop) == "archived"


def test_an_owner_cannot_approve_another_orgs_memory(client, pg_conn, org_id):
    theirs = memory.remember(pg_conn, _other_org(pg_conn), kind="lesson", content="Theirs.", source="retrospective")

    resp = client.post(f"/orgs/{org_id}/memory/{theirs}/approve", follow_redirects=False)

    assert "could not be approved" in unquote(resp.headers["location"])
    assert _status(pg_conn, theirs) == "proposed"


def test_a_malformed_memory_id_is_a_friendly_error_not_a_crash(client, org_id):
    resp = client.post(f"/orgs/{org_id}/memory/not-a-uuid/archive", follow_redirects=False)

    assert resp.status_code == 303 and "could not be removed" in unquote(resp.headers["location"])


def test_a_plain_member_gets_403_on_every_memory_route(member_client, pg_conn, org_id):
    mid = memory.remember(pg_conn, org_id, kind="lesson", content="x", source="retrospective")

    assert member_client.get(f"/orgs/{org_id}/memory").status_code == 403
    assert member_client.post(f"/orgs/{org_id}/memory", data={"kind": "fact", "content": "x"}).status_code == 403
    assert member_client.post(f"/orgs/{org_id}/memory/{mid}/approve").status_code == 403
    assert member_client.post(f"/orgs/{org_id}/memory/{mid}/archive").status_code == 403
