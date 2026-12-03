"""Founder and operator privacy boundary (AGENTS.md): an operator account never enters a team's
workspace, even when it holds a membership -- on any web route under /orgs/{org_id}/ or through an
assistant connected with the MCP connector."""
import re
import uuid

import pytest
from pmo_agents import mcp_auth
from webapp.main import app


def _walk(routes):
    """Every route, including those inside included routers (which newer FastAPI wraps)."""
    for route in routes:
        if type(route).__name__ == "_IncludedRouter":
            yield from _walk(route.original_router.routes)
        elif hasattr(route, "methods") and hasattr(route, "path"):
            yield route


# Pages an operator is meant to use, which show no workspace content: the admin dashboard's account
# summary, and customer-initiated support cases (AGENTS.md allows both).
OPERATOR_PAGES = ("/admin/", "/support/cases/")
# Static redirects that only point at another /orgs/ page (which then refuses the operator).
REDIRECT_ONLY = {"/orgs/{org_id}/getting-started", "/orgs/{org_id}/notifications", "/orgs/{org_id}/suggestions"}


def _org_routes():
    for route in _walk(app.routes):
        if ("{org_id" in route.path and "GET" in (route.methods or ())
                and not route.path.startswith(OPERATOR_PAGES) and route.path not in REDIRECT_ONLY):
            yield route.path


def _fill(path: str, org_id: str) -> str:
    def value(m):
        name = m.group(1).split(":")[0]
        if name == "org_id":
            return org_id
        if "id" in name or name.endswith("_uuid"):
            return str(uuid.uuid4())
        return "x"
    return re.sub(r"\{([^}]+)\}", value, path)


ORG_PATHS = sorted(set(_org_routes()))


def test_there_are_org_routes_to_check():
    assert len(ORG_PATHS) > 20


@pytest.mark.parametrize("path", ORG_PATHS)
def test_an_operator_member_is_refused_on_every_org_page(client, org_id, test_user, path):
    test_user["is_operator"] = True
    resp = client.get(_fill(path, org_id), follow_redirects=False)
    # 404 only where the page itself is switched off on this site (feature flags), before any access.
    assert resp.status_code in (403, 404), (path, resp.status_code)
    if resp.status_code == 404:
        test_user["is_operator"] = False
        assert client.get(_fill(path, org_id), follow_redirects=False).status_code == 404, path


@pytest.mark.parametrize("path", sorted(REDIRECT_ONLY))
def test_redirect_only_pages_send_an_operator_to_a_page_that_refuses_them(client, org_id, test_user, path):
    test_user["is_operator"] = True
    resp = client.get(_fill(path, org_id), follow_redirects=False)
    for _ in range(3):  # a retired page may redirect through another retired page
        if resp.status_code != 303:
            break
        assert resp.headers["location"].startswith(f"/orgs/{org_id}/")
        resp = client.get(resp.headers["location"], follow_redirects=False)
    assert resp.status_code == 403


def test_the_same_member_without_the_operator_flag_still_gets_in(client, org_id, test_user):
    test_user["is_operator"] = False
    assert client.get(f"/orgs/{org_id}/today", follow_redirects=False).status_code == 200


def test_an_operator_cannot_approve_an_assistant_for_a_team(pg_conn, org_id, test_user):
    pg_conn.execute("UPDATE users SET is_operator = true WHERE id = %s", (test_user["id"],))
    with pytest.raises(ValueError, match="Operator accounts"):
        mcp_auth.approve(pg_conn, str(uuid.uuid4()), str(test_user["id"]), str(org_id), ["read"])


def test_an_existing_assistant_grant_stops_working_once_the_account_is_an_operator(pg_conn, org_id, test_user):
    pg_conn.execute("INSERT INTO mcp_clients (client_id, client_info) VALUES ('test-client', '{}'::jsonb)")
    grant = pg_conn.execute(
        "INSERT INTO mcp_grants (client_id, user_id, org_id, scopes) VALUES ('test-client', %s, %s, %s) RETURNING id",
        (test_user["id"], org_id, ["read"]),
    ).fetchone()["id"]
    token = "operator-boundary-test-token"
    pg_conn.execute(
        "INSERT INTO mcp_tokens (token_hash, grant_id, kind, params, expires_at) "
        "VALUES (%s, %s, 'access', '{}'::jsonb, now() + interval '1 hour')",
        (mcp_auth._hash(token), grant),
    )
    pg_conn.execute("UPDATE users SET is_operator = true WHERE id = %s", (test_user["id"],))
    assert mcp_auth._live_token(pg_conn, token, "access") is None


def test_an_operator_cannot_finish_connecting_a_teams_tool(pg_conn, org_id, test_user):
    from fastapi import HTTPException
    from webapp import oauth_state
    token = oauth_state.issue(pg_conn, "calendar_google", str(test_user["id"]), org_id=str(org_id))
    pg_conn.execute("UPDATE users SET is_operator = true WHERE id = %s", (test_user["id"],))
    with pytest.raises(HTTPException) as err:
        oauth_state.consume(pg_conn, token, "calendar_google", str(test_user["id"]))
    assert err.value.status_code == 403
