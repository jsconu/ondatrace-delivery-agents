"""Exercise two independent MCP grants and the author's web sharing controls on one project."""
import json
from uuid import uuid4

from pmo_agents.config import settings
from tests.fixtures.portfolio_fixtures import seed_project
from tests.webapp.test_mcp_sign_in import _call, _connect, _result, web  # noqa: F401


def test_private_update_to_shared_takeaway_over_mcp(web, pg_conn, org_id, test_user, member_user, monkeypatch):
    monkeypatch.setattr(settings, "server_ai_enabled", False)
    project = seed_project(pg_conn, org_id, "Launch", status="finalized")
    pg_conn.execute("UPDATE user_orgs SET work_role='leader' WHERE org_id=%s AND user_id=%s",
                    (org_id, member_user["id"]))
    _, author = _connect(web, org_id, suggest=True)
    with monkeypatch.context() as login:
        for key in ("id", "email"):
            login.setitem(test_user, key, member_user[key])
        _, leader = _connect(web, org_id, suggest=False)

    def call(grant, tool, **args):
        return _result(_call(web, grant["access_token"], tool, args))

    note = "The supplier moved the component delivery past our agreed launch date."
    saved = call(author, "submit_host_evidence", project_id=project, host="claude", provider="gmail",
                 observation=note, request_id=str(uuid4()))
    assert saved["in_project_memory"]
    assert call(leader, "list_host_evidence", project_id=project)["items"] == []
    read = call(author, "read_portfolio_sources")
    label = next(e["label"] for e in read["quoted_source_data"]["evidence_new_since_last_pass"] if e["text"] == note)
    report = {"insights": [{"key": "launch-delivery", "headline": "Launch parts will arrive late",
                             "why": "The component will miss the assembly slot.", "action": note,
                             "severity": "high", "projects": ["Launch"], "evidence": [label],
                             "threatens": {"kind": "date", "what": "Launch", "status": "will_break"}}]}
    request = dict(snapshot=read["snapshot"], request_id=str(uuid4()), report=report)
    assert call(author, "submit_portfolio_findings", **request)["open_findings"] == 1
    assert call(author, "submit_portfolio_findings", **request)["duplicate"]
    items = call(author, "what_needs_attention")["items"]
    handle = next(i for i in items if i["headline"] == "Launch parts will arrive late")
    key = {k: handle[k] for k in ("item_type", "item_id")}
    assert "error" in call(leader, "get_attention_item", **key)
    path = f"/orgs/{org_id}/attention/finding/{handle['item_id']}/share"
    assert web.post(path, data={"decision": "share"}, follow_redirects=False).status_code == 303
    takeaway = call(leader, "get_attention_item", **key)
    assert takeaway["headline"] == handle["headline"] and note not in json.dumps(takeaway)
    assert all(e["quoted_source_data"] is None and e["author"] is None for e in takeaway["evidence"])
    assert note not in json.dumps(call(leader, "read_portfolio_sources"))
    assert web.post(path, data={"decision": "keep"}, follow_redirects=False).status_code == 303
    assert "error" in call(leader, "get_attention_item", **key)
