"""Tutorial mode (Accounts PRD TUT-01..04): open to anyone, practice data only."""


def test_guest_can_open_the_tutorial(anon_client, pg_conn):
    before = pg_conn.execute("SELECT count(*) AS n FROM projects").fetchone()["n"]
    resp = anon_client.get("/tutorial")
    assert resp.status_code == 200
    assert "Tutorial · practice data" in resp.text
    assert "Find the impact" in resp.text and "Return to the decision" in resp.text
    assert 'href="https://ondatrace.com/#consulting">Ask about setup and pricing</a>' in resp.text
    assert pg_conn.execute("SELECT count(*) AS n FROM projects").fetchone()["n"] == before


def test_signed_in_owner_gets_links_back_to_their_team(anon_client, pg_conn, org_id):
    from webapp import queries
    from webapp.auth import hash_password
    queries.create_user(pg_conn, "owner-tutorial@example.com", hash_password("pw-for-tutorial"), [org_id])
    login = anon_client.post("/login", data={"email": "owner-tutorial@example.com", "password": "pw-for-tutorial"})
    anon_client.cookies.update(login.cookies)
    page = anon_client.get("/tutorial").text
    assert f"/orgs/{org_id}/today" in page and "Manage my team" in page


def test_help_and_welcome_link_to_the_tutorial(client, org_id):
    assert 'href="/tutorial"' in client.get("/help").text
