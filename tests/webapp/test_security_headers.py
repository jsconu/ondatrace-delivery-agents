"""Browser security headers: every response gets the basics, HTML pages also refuse framing and limit
browser features, and HTTPS is enforced outside local development."""
from pmo_agents.config import settings


def test_login_page_gets_html_headers(anon_client):
    resp = anon_client.get("/login")
    assert resp.status_code == 200
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["content-security-policy"] == "frame-ancestors 'none'"
    assert resp.headers["permissions-policy"].startswith("microphone=(self)")
    assert resp.headers["cross-origin-opener-policy"] == "same-origin"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["referrer-policy"] == "strict-origin-when-cross-origin"


def test_mcp_approval_page_cannot_be_framed(client):
    # These pages hand out access to someone's account; an unknown code shows the expired page.
    resp = client.get("/mcp/approve/not-a-real-code")
    assert resp.status_code == 410
    assert resp.headers.get_list("x-frame-options") == ["DENY"]
    assert resp.headers.get_list("content-security-policy") == ["frame-ancestors 'none'"]


def test_mcp_json_endpoints_get_only_the_basics(anon_client):
    token = anon_client.post("/token", data={"grant_type": "authorization_code", "code": "nope"})
    assert token.status_code in (400, 401)
    assert token.headers["content-type"].startswith("application/json")
    assert token.headers["x-content-type-options"] == "nosniff"
    assert "x-frame-options" not in token.headers

    mcp = anon_client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert mcp.status_code == 401
    assert mcp.headers["x-content-type-options"] == "nosniff"
    assert "x-frame-options" not in mcp.headers
    assert "content-security-policy" not in mcp.headers


def test_hsts_only_outside_local(anon_client, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "local")
    assert "strict-transport-security" not in anon_client.get("/login").headers

    monkeypatch.setattr(settings, "app_env", "production")
    assert anon_client.get("/login").headers["strict-transport-security"] == "max-age=31536000"


def test_static_files_get_nosniff(anon_client):
    resp = anon_client.get("/static/help_voice.js")
    assert resp.status_code == 200
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert "x-frame-options" not in resp.headers
