def test_opting_out_sets_the_db_column(client, pg_conn, test_user):
    resp = client.post("/analytics-opt-out", data={"opt_out": "true", "next": "/orgs"})
    assert resp.status_code == 200
    row = pg_conn.execute(
        "SELECT analytics_opt_out FROM users WHERE id = %s", (test_user["id"],)
    ).fetchone()
    assert row["analytics_opt_out"] is True


def test_opting_back_in_clears_the_db_column(client, pg_conn, test_user):
    client.post("/analytics-opt-out", data={"opt_out": "true", "next": "/orgs"})
    client.post("/analytics-opt-out", data={"opt_out": "false", "next": "/orgs"})
    row = pg_conn.execute(
        "SELECT analytics_opt_out FROM users WHERE id = %s", (test_user["id"],)
    ).fetchone()
    assert row["analytics_opt_out"] is False


def test_footer_toggle_reflects_current_state(client, pg_conn, test_user):
    """The footer toggle is inside base.html's {% if user %} block, which reads
    request.state.user -- the client fixture's own default get_current_user override never sets
    that (a documented gotcha, see test_help_routes.py), so this test overrides it locally with a
    version that does, exactly like the real-user_level tests elsewhere in this suite."""
    from fastapi import Request

    from webapp.auth import get_current_user
    from webapp.main import app

    def _override_with_state(request: Request):
        row = pg_conn.execute(
            "SELECT analytics_opt_out FROM users WHERE id = %s", (test_user["id"],)
        ).fetchone()
        user = {**test_user, "analytics_opt_out": row["analytics_opt_out"]}
        request.state.user = user
        return user

    app.dependency_overrides[get_current_user] = _override_with_state

    resp = client.get("/orgs")
    assert "Stop sharing usage data" in resp.text

    client.post("/analytics-opt-out", data={"opt_out": "true", "next": "/orgs"})
    resp = client.get("/orgs")
    assert "Share usage data" in resp.text
