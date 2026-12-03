"""Anonymous MCP endpoints (/register, /authorize) are limited per client address and registrations are small,
and registrations nobody approved are cleaned up (webapp/mcp_http.py, pmo_agents/mcp_auth.py)."""
import pytest

import webapp.rate_limit as rate_limit
from pmo_agents import mcp_auth
from pmo_agents.config import settings
from tests.webapp.conftest import _NoCommitConnProxy
from tests.webapp.test_mcp_sign_in import REDIRECT, RESOURCE, _pkce, web  # noqa: F401 - web is a fixture


@pytest.fixture(autouse=True)
def real_rate_limiting(monkeypatch, pg_conn):
    monkeypatch.setattr(settings, "rate_limiting_enabled", True)
    monkeypatch.setattr(rate_limit, "_rate_limit_conn", lambda: _NoCommitConnProxy(pg_conn))


def _register(web, name="Test Assistant"):
    return web.post("/register", json={"redirect_uris": [REDIRECT], "client_name": name, "token_endpoint_auth_method": "none"})


def test_registration_is_limited_per_address(web, pg_conn):
    assert all(_register(web).status_code == 201 for _ in range(60))
    blocked = _register(web)
    assert blocked.status_code == 429 and blocked.json()["error"] == "temporarily_unavailable"
    assert blocked.headers["retry-after"] and "no-store" in blocked.headers["cache-control"]
    assert pg_conn.execute("SELECT count(*) AS n FROM mcp_clients").fetchone()["n"] == 60  # the refused call wrote nothing


def test_a_forged_forwarded_header_does_not_open_a_fresh_allowance(web):
    for _ in range(60):
        _register(web)
    assert web.post("/register", headers={"X-Forwarded-For": "203.0.113.9"}, json={
        "redirect_uris": [REDIRECT], "client_name": "x", "token_endpoint_auth_method": "none"}).status_code == 429


def test_starting_an_authorization_is_limited_too(web, pg_conn):
    client_id = _register(web).json()["client_id"]
    _, challenge = _pkce()
    params = {"response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT, "code_challenge": challenge,
              "code_challenge_method": "S256", "resource": RESOURCE}
    assert all(web.get("/authorize", params=params, follow_redirects=False).status_code == 302 for _ in range(120))
    assert web.get("/authorize", params=params, follow_redirects=False).status_code == 429


def test_an_oversized_registration_is_refused_before_anything_is_stored(web, pg_conn):
    huge = {"redirect_uris": [REDIRECT], "client_name": "x", "token_endpoint_auth_method": "none", "padding": "A" * 20000}
    refused = web.post("/register", json=huge)
    assert refused.status_code == 413 and refused.json()["error"] == "invalid_client_metadata"
    assert pg_conn.execute("SELECT count(*) AS n FROM mcp_clients").fetchone()["n"] == 0
    assert _register(web).status_code == 201  # a normal one still works


def test_registrations_nobody_approved_are_dropped_after_a_week_but_used_ones_stay(web, pg_conn, org_id, test_user):
    unused = _register(web, "Unused").json()["client_id"]
    used = _register(web, "Used").json()["client_id"]
    pg_conn.execute("INSERT INTO mcp_grants (client_id, user_id, org_id, scopes) VALUES (%s, %s, %s, %s)",
                    (used, test_user["id"], org_id, ["read"]))
    fresh = _register(web, "Fresh").json()["client_id"]
    pg_conn.execute("UPDATE mcp_clients SET created_at = now() - interval '8 days' WHERE client_id = ANY(%s)", ([unused, used],))

    assert mcp_auth.expire_old(pg_conn) >= 1
    left = {r["client_id"] for r in pg_conn.execute("SELECT client_id FROM mcp_clients").fetchall()}
    assert left == {used, fresh}


@pytest.mark.parametrize('path', ['/token', '/revoke'])
def test_token_and_revocation_requests_are_bounded_before_cimd_fetch(web, path, monkeypatch):
    from webapp.mcp_http import _ANONYMOUS_LIMITS
    from pmo_agents import mcp_cimd
    monkeypatch.setitem(_ANONYMOUS_LIMITS, (path, 'POST'), ('mcp_test_cimd', 2, 3600))
    monkeypatch.setattr(mcp_cimd, '_download', lambda url: pytest.fail('rate-limited request must not fetch metadata'))
    for _ in range(2):
        web.post(path, data={})
    response = web.post(path, data={'client_id':'https://assistant.example/client.json', 'resource':RESOURCE})
    assert response.status_code == 429 and 'retry-after' in response.headers
