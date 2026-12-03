import asyncio
import json
import pytest
from contextlib import nullcontext
from html.parser import HTMLParser
from uuid import uuid4

from pmo_agents import support_cases
from pmo_agents.mcp_server import build_server

URI = "ui://ondatrace/workspace-v31.html"


@pytest.mark.parametrize("name,args,table",[
    ("create_support_case",{"summary":"Issue","description":"Safe detail","request_id":str(uuid4())},"support_cases"),
    ("claim_triage_updates",{"request_id":str(uuid4())},"assistant_triage_batches"),
    ("prepare_portfolio_review",{"request_id":str(uuid4()),"period_start":"2026-11-02","period_end":"2026-11-06"},"portfolio_review_revisions"),
])
def test_stale_account_guard_prevents_writes_in_same_org(pg_conn,org_id,member_id,name,args,table):
    app = server(pg_conn,org_id,member_id)
    result = tool(app,name,{**args,"expected_org_id":org_id,"expected_user_id":str(uuid4())})
    assert "account changed" in result["error"]
    assert pg_conn.execute(f"SELECT count(*) AS n FROM {table} WHERE org_id=%s",(org_id,)).fetchone()["n"] == 0


def tool(server, name, args=None):
    result = asyncio.run(server.call_tool(name, args or {}))
    return json.loads(result.content[0].text)


def server(pg_conn, org_id, member_id, scopes=None):
    identity = None if scopes is None else lambda: (org_id, member_id, frozenset(scopes))
    return build_server(org_id, member_id, connect=lambda: nullcontext(pg_conn), identity=identity)


def test_app_resource_is_self_contained_and_linked_to_read_tool():
    app = build_server(
        "00000000-0000-4000-8000-000000000000",
        "00000000-0000-4000-8000-000000000001",
        connect=lambda: None,
    )
    tools = {t.name: t for t in asyncio.run(app.list_tools())}
    metadata = tools["open_ondatrace"].model_dump(by_alias=True)["_meta"]
    assert metadata["ui"]["resourceUri"] == URI
    assert tools["open_ondatrace"].annotations.read_only_hint
    resources = asyncio.run(app.read_resource(URI))
    assert resources[0].mime_type == "text/html;profile=mcp-app"
    html = resources[0].content
    assert "case-form" in html and "APP_SCRIPT" not in html

    class Scripts(HTMLParser):
        def __init__(self):
            super().__init__()
            self.sources = []

        def handle_starttag(self, tag, attrs):
            if tag == "script":
                self.sources.append(dict(attrs).get("src"))

    parser = Scripts()
    parser.feed(html)
    assert parser.sources == [None]


def test_workspace_scopes_cases_to_reporter_and_current_org(pg_conn, org_id, member_id):
    mine = support_cases.create_case(
        pg_conn, org_id, member_id, "My case", "Safe detail", str(uuid4())
    )
    other = str(
        pg_conn.execute(
            "INSERT INTO users(email,password_hash) VALUES ('other-card@example.com','x') RETURNING id"
        ).fetchone()["id"]
    )
    pg_conn.execute("INSERT INTO user_orgs(org_id,user_id) VALUES (%s,%s)", (org_id, other))
    support_cases.create_case(pg_conn, org_id, other, "Other case", "Other detail", str(uuid4()))
    workspace = tool(server(pg_conn, org_id, member_id), "open_ondatrace")
    assert workspace["organization_id"] == org_id
    assert workspace["can_suggest"] is True
    assert [str(c["id"]) for c in workspace["support_cases"]] == [str(mine["id"])]
    assert "Other detail" not in json.dumps(workspace)


def test_read_only_workspace_does_not_file_cases(pg_conn, org_id, member_id):
    app = server(pg_conn, org_id, member_id, {"read"})
    assert tool(app, "open_ondatrace")["can_suggest"] is False
    result = tool(
        app,
        "create_support_case",
        {
            "summary": "Help",
            "description": "Safe detail",
            "request_id": str(uuid4()),
            "expected_org_id": org_id,
        },
    )
    assert "error" in result
    assert support_cases.list_mine(pg_conn, member_id) == []


def test_card_submission_rejects_changed_org_and_retries_original_key(pg_conn, org_id, member_id):
    app = server(pg_conn, org_id, member_id)
    args = {
        "summary": "Help",
        "description": "Safe detail",
        "request_id": str(uuid4()),
        "expected_org_id": str(uuid4()),
    }
    assert "error" in tool(app, "create_support_case", args)
    args["expected_org_id"] = org_id
    first = tool(app, "create_support_case", args)
    second = tool(app, "create_support_case", args)
    assert first["id"] == second["id"]
    assert first["first_response_due_at"] == second["first_response_due_at"]
    assert len(support_cases.list_mine(pg_conn, member_id)) == 1


def test_workspace_rechecks_membership(pg_conn, org_id, member_id):
    app = server(pg_conn, org_id, member_id)
    pg_conn.execute("DELETE FROM user_orgs WHERE org_id=%s AND user_id=%s", (org_id, member_id))
    assert "error" in tool(app, "open_ondatrace")


@pytest.mark.parametrize("old", ["ui://ondatrace/workspace-v12.html", "ui://ondatrace/workspace-v1.html"])
def test_a_chat_holding_an_earlier_card_address_still_gets_the_current_card(old):
    app = build_server("00000000-0000-4000-8000-000000000000", "00000000-0000-4000-8000-000000000001",
                       connect=lambda: None)
    current = asyncio.run(app.read_resource(URI))[0]
    earlier = asyncio.run(app.read_resource(old))[0]
    assert earlier.mime_type == current.mime_type == "text/html;profile=mcp-app"
    assert earlier.content == current.content
    with pytest.raises(Exception):
        asyncio.run(app.read_resource("ui://ondatrace/workspace-vx.html"))


def test_card_declares_its_claude_origin_only_when_the_public_address_is_known(monkeypatch):
    from pmo_agents import mcp_server
    # Anthropic's documented example: https://example.com/mcp -> c3d80a4ed901ee05b21755a88273b4a4.
    assert mcp_server._card_domain("https://example.com/") == "c3d80a4ed901ee05b21755a88273b4a4.claudemcpcontent.com"
    assert mcp_server._card_domain("") is None

    def card_ui():
        app = build_server("00000000-0000-4000-8000-000000000000", "00000000-0000-4000-8000-000000000001",
                           connect=lambda: None)
        listed = {str(r.uri): r for r in asyncio.run(app.list_resources())}
        return listed[URI].model_dump(by_alias=True)["_meta"]["ui"]

    monkeypatch.setattr(mcp_server.settings, "app_base_url", "")
    assert card_ui() == {"csp": {"connectDomains": [], "resourceDomains": []}}
    monkeypatch.setattr(mcp_server.settings, "app_base_url", "https://example.com")
    assert card_ui()["domain"] == "c3d80a4ed901ee05b21755a88273b4a4.claudemcpcontent.com"
