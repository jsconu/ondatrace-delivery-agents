"""Named-customer rollout over real HTTP MCP: while assistants are paused for the pilot, only an enabled customer can
connect one, reading comes first, and switching the customer off stops the next request (MCP-05)."""
import uuid

import pytest

import webapp.main as main
from pmo_agents import mcp_rollout
from pmo_agents.config import settings
from tests.webapp.test_mcp_sign_in import (  # noqa: F401 - web is a fixture
    REDIRECT, _approve, _call, _connect, _register, _result, _start, web,
)


@pytest.fixture(autouse=True)
def paused_for_the_pilot(monkeypatch):
    monkeypatch.setattr(settings, "pilot_paused_features", ["mcp"])
    monkeypatch.setattr(main, "_ROLLOUT_OPEN_TTL", 0.0)  # tests change the list between requests


def test_nothing_is_reachable_until_a_customer_is_enabled(web, org_id):
    assert web.post("/register", json={"redirect_uris": [REDIRECT], "client_name": "A",
                                       "token_endpoint_auth_method": "none"}).status_code == 404
    assert web.get("/.well-known/oauth-protected-resource/mcp").status_code == 404
    assert web.get("/account/assistants").status_code == 404


def test_an_enabled_customer_connects_read_first_and_suggestions_are_a_separate_switch(web, pg_conn, org_id):
    mcp_rollout.enable_org(pg_conn, org_id, "ops@ondatrace.com")

    _, tokens = _connect(web, org_id, suggest=True)  # the person asks for suggest; the customer's rollout does not allow it
    assert tokens["scope"] == "read"
    assert "projects" in _result(_call(web, tokens["access_token"], "list_projects"))
    assert "read only" in _result(_call(web, tokens["access_token"], "add_signal", {"text": "x"}))["error"]

    mcp_rollout.enable_org(pg_conn, org_id, "ops@ondatrace.com", allow_suggest=True)
    _, wider = _connect(web, org_id, suggest=True)
    assert wider["scope"] == "read suggest"
    assert _result(_call(web, wider["access_token"], "add_signal", {"text": "UAT moved."}))["added"]
    # An older, wider token is cut back too if the customer's suggestions are switched off again.
    mcp_rollout.enable_org(pg_conn, org_id, "ops@ondatrace.com", allow_suggest=False)
    assert "read only" in _result(_call(web, wider["access_token"], "add_signal", {"text": "again"}))["error"]


def test_switching_the_customer_off_stops_the_next_request_and_back_on_restores_it(web, pg_conn, org_id):
    mcp_rollout.enable_org(pg_conn, org_id, "ops")
    _, tokens = _connect(web, org_id)
    assert "projects" in _result(_call(web, tokens["access_token"], "list_projects"))

    mcp_rollout.disable_org(pg_conn, org_id, "ops", reason="incident")
    assert _call(web, tokens["access_token"], "list_projects").status_code in (401, 404)

    mcp_rollout.enable_org(pg_conn, org_id, "ops")
    assert "projects" in _result(_call(web, tokens["access_token"], "list_projects"))


def test_ending_connections_means_turning_it_back_on_is_not_enough(web, pg_conn, org_id):
    mcp_rollout.enable_org(pg_conn, org_id, "ops")
    _, tokens = _connect(web, org_id)
    mcp_rollout.disable_org(pg_conn, org_id, "ops", revoke_grants=True)
    mcp_rollout.enable_org(pg_conn, org_id, "ops")
    assert _call(web, tokens["access_token"], "list_projects").status_code == 401


def test_a_member_of_a_customer_that_is_not_enabled_cannot_connect_an_assistant(web, pg_conn, org_id, test_user):
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Not enabled') RETURNING id").fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (test_user["id"], other))
    mcp_rollout.enable_org(pg_conn, org_id, "ops")

    path, _ = _start(web, _register(web))
    page = web.get(path)
    assert "Not enabled" not in page.text  # the choice offers only enabled organizations
    refused = web.post(path, data={"decision": "approve", "org_id": other}, follow_redirects=False)
    assert refused.status_code == 403 and "aren't enabled for your team" in refused.text
    assert pg_conn.execute("SELECT count(*) AS n FROM mcp_grants").fetchone()["n"] == 0


def test_a_customer_limited_to_named_people_refuses_everyone_else(web, pg_conn, org_id, test_user):
    someone_else = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('p@example.com', 'x') RETURNING id").fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (someone_else, org_id))
    mcp_rollout.enable_org(pg_conn, org_id, "ops", allowed_user_ids=[someone_else])

    path, _ = _start(web, _register(web))
    page = web.get(path)
    assert page.status_code == 403 and "aren't enabled for your team" in page.text


def test_every_tool_call_over_http_is_audited_to_its_grant(web, pg_conn, org_id, test_user):
    mcp_rollout.enable_org(pg_conn, org_id, "ops", allow_suggest=True)
    _, tokens = _connect(web, org_id)
    _result(_call(web, tokens["access_token"], "list_projects"))
    _result(_call(web, tokens["access_token"], "add_signal", {"text": "CONFIDENTIAL-7731"}))

    rows = pg_conn.execute("SELECT * FROM mcp_audit_events ORDER BY id").fetchall()
    assert [(r["tool"], r["outcome"], r["transport"]) for r in rows] == [
        ("list_projects", "success", "http"), ("add_signal", "success", "http")]
    grant = str(pg_conn.execute("SELECT id FROM mcp_grants").fetchone()["id"])
    assert {str(r["grant_id"]) for r in rows} == {grant} and {str(r["user_id"]) for r in rows} == {str(test_user["id"])}
    assert "CONFIDENTIAL-7731" not in pg_conn.execute("SELECT string_agg(row_to_json(e)::text, '') AS t FROM mcp_audit_events e").fetchone()["t"]
    assert tokens["access_token"] not in pg_conn.execute("SELECT string_agg(row_to_json(e)::text, '') AS t FROM mcp_audit_events e").fetchone()["t"]


def test_org_admins_see_their_own_assistant_activity_and_nobody_elses(web, pg_conn, org_id, test_user):
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()["id"])
    from pmo_agents import mcp_audit
    mcp_audit.record(pg_conn, request_id=str(uuid.uuid4()), transport="http", tool="secret_tool_of_other_org",
                     outcome="success", latency_ms=1, org_id=other, user_id=str(test_user["id"]))
    mcp_audit.record(pg_conn, request_id=str(uuid.uuid4()), transport="http", tool="list_projects",
                     outcome="success", latency_ms=1, org_id=org_id, user_id=str(test_user["id"]))
    page = web.get(f"/orgs/{org_id}/assistant-activity")
    assert page.status_code == 200 and "list_projects" in page.text
    assert "secret_tool_of_other_org" not in page.text
    assert web.get(f"/orgs/{other}/assistant-activity").status_code in (302, 303, 403, 404)


@pytest.fixture()
def operator_client(pg_conn, test_user, fake_stripe_client):
    from fastapi.testclient import TestClient
    from webapp.auth import get_current_user
    from webapp.deps import get_db, get_stripe_client
    app = main.app

    def _db():
        yield pg_conn
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda: {**test_user, "is_operator": True}
    app.dependency_overrides[get_stripe_client] = lambda: fake_stripe_client
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_an_operator_enables_and_disables_a_customer_from_the_admin_page(operator_client, pg_conn, org_id, test_user):
    page = operator_client.get("/admin/mcp")
    assert page.status_code == 200 and "Customers enabled for assistants" in page.text and "No customer is enabled" in page.text

    done = operator_client.post("/admin/mcp/enable", data={
        "org_id": org_id, "note": "cohort 1", "days": "30", "designated_emails": test_user["email"]}, follow_redirects=False)
    assert done.status_code == 303
    (row,) = mcp_rollout.list_rollout(pg_conn)
    assert row["active"] and not row["allow_suggest"] and row["expires_at"] and len(row["allowed_user_ids"]) == 1
    assert row["enabled_by"] == test_user["email"]
    assert "Read only" in operator_client.get("/admin/mcp").text

    operator_client.post("/admin/mcp/disable", data={"org_id": org_id, "reason": "done", "revoke_grants": "yes"})
    assert not mcp_rollout.list_rollout(pg_conn)[0]["active"]


def test_designating_someone_outside_the_organization_is_refused(operator_client, pg_conn, org_id):
    operator_client.post("/admin/mcp/enable", data={"org_id": org_id, "designated_emails": "stranger@example.com"})
    assert mcp_rollout.list_rollout(pg_conn) == []
