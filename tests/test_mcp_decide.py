"""Approving or declining a proposal from the assistant's card: separate permission, card-only tool, web rules."""
import asyncio
import json
from contextlib import contextmanager

import pytest

from pmo_agents.config import settings
from pmo_agents.mcp_server import build_server, propose_change

OTHER_ID = "11111111-1111-4111-8111-111111111111"


def _project(conn, org_id, name="Acme Rollout"):
    return str(conn.execute(
        "INSERT INTO projects (org_id, project_name, status, target_completion_date) "
        "VALUES (%s, %s, 'finalized', NULL) RETURNING id", (org_id, name)).fetchone()["id"])


def _proposal(conn, org_id, member_id, project=None):
    project = project or _project(conn, org_id)
    from pmo_agents.project_members import set_project_member
    set_project_member(conn, org_id, project, member_id, "manager")
    result = propose_change(conn, org_id, member_id, project, "target_completion_date", "2027-01-15", "Vendor slipped")
    return project, result["proposal_id"]


def _status(conn, proposal):
    return conn.execute("SELECT status FROM state_change_proposals WHERE id = %s", (proposal,)).fetchone()["status"]


@pytest.fixture
def server_for(pg_conn, monkeypatch):
    monkeypatch.setattr(settings, "mcp_quota_enabled", False)

    @contextmanager
    def connect():
        yield pg_conn

    def make(org, member, scopes=("read", "suggest", "decide")):
        server = build_server(connect=connect, identity=lambda: (org, member, frozenset(scopes)))
        server._test_decision_identity = (org, member)
        return server
    return make


def call(server, tool, arguments=None):
    arguments = dict(arguments or {})
    if tool == "decide_proposal":
        org, member = server._test_decision_identity
        arguments.setdefault("expected_org_id", org)
        arguments.setdefault("expected_user_id", member)
    result = asyncio.run(server.call_tool(tool, arguments))
    return json.loads(result.content[0].text)


def test_the_decide_tool_is_for_the_card_only(server_for, org_id, member_id):
    tools = {t.name: t for t in asyncio.run(server_for(org_id, member_id).list_tools())}
    assert tools["decide_proposal"].meta["ui"]["visibility"] == ["app"]
    hidden = [n for n, t in tools.items() if (t.meta or {}).get("ui", {}).get("visibility") == ["app"]]
    assert set(hidden) == {"calendar_invite_link", "forecast_date", "request_date_check", "decide_proposal", "prepare_followup_message", "send_followup_message", "schedule_followup_meeting", "record_jira_date_reply", "get_smartsheet_permissions"}


def test_switched_off_nothing_can_be_decided(server_for, pg_conn, org_id, member_id, monkeypatch):
    monkeypatch.setattr(settings, "mcp_decide_enabled", False)
    _, proposal = _proposal(pg_conn, org_id, member_id)
    result = call(server_for(org_id, member_id), "decide_proposal", {"proposal_id": proposal, "decision": "accept"})
    assert "not turned on" in result["error"]
    assert _status(pg_conn, proposal) == "open"


def test_a_connection_without_the_decide_permission_cannot_decide(server_for, pg_conn, org_id, member_id, monkeypatch):
    monkeypatch.setattr(settings, "mcp_decide_enabled", True)
    _, proposal = _proposal(pg_conn, org_id, member_id)
    for scopes in (("read",), ("read", "suggest")):
        result = call(server_for(org_id, member_id, scopes), "decide_proposal",
                      {"proposal_id": proposal, "decision": "accept"})
        assert "not given permission" in result["error"]
    assert _status(pg_conn, proposal) == "open"


def test_approving_applies_the_change_under_the_persons_name_and_is_audited(server_for, pg_conn, org_id, member_id,
                                                                            monkeypatch):
    monkeypatch.setattr(settings, "mcp_decide_enabled", True)
    project, proposal = _proposal(pg_conn, org_id, member_id)
    result = call(server_for(org_id, member_id), "decide_proposal", {"proposal_id": proposal, "decision": "accept"})
    assert result["status"] == "accepted" and result["applied"] is True
    row = pg_conn.execute("SELECT status, reviewed_by FROM state_change_proposals WHERE id = %s", (proposal,)).fetchone()
    assert row["status"] == "accepted" and row["reviewed_by"] == "member@example.com"
    date = pg_conn.execute("SELECT target_completion_date FROM projects WHERE id = %s", (project,)).fetchone()
    assert str(date["target_completion_date"]) == "2027-01-15"
    audit = pg_conn.execute("SELECT outcome, proposal_id FROM mcp_audit_events WHERE tool = 'decide_proposal' "
                            "ORDER BY id DESC LIMIT 1").fetchone()
    assert audit["outcome"] == "success" and str(audit["proposal_id"]) == proposal


def test_declining_and_setting_aside_change_nothing_in_the_project(server_for, pg_conn, org_id, member_id, monkeypatch):
    monkeypatch.setattr(settings, "mcp_decide_enabled", True)
    for decision, status in (("reject", "rejected"), ("defer", "deferred")):
        project, proposal = _proposal(pg_conn, org_id, member_id, _project(pg_conn, org_id, "P " + decision))
        result = call(server_for(org_id, member_id), "decide_proposal", {"proposal_id": proposal, "decision": decision})
        assert result["status"] == status and result["applied"] is False
        date = pg_conn.execute("SELECT target_completion_date FROM projects WHERE id = %s", (project,)).fetchone()
        assert date["target_completion_date"] is None


def test_a_proposal_is_decided_once(server_for, pg_conn, org_id, member_id, monkeypatch):
    monkeypatch.setattr(settings, "mcp_decide_enabled", True)
    _, proposal = _proposal(pg_conn, org_id, member_id)
    server = server_for(org_id, member_id)
    call(server, "decide_proposal", {"proposal_id": proposal, "decision": "reject"})
    again = call(server, "decide_proposal", {"proposal_id": proposal, "decision": "accept"})
    assert "error" in again or again.get("duplicate")
    assert _status(pg_conn, proposal) == "rejected"


def test_bad_requests_are_refused_without_a_decision(server_for, pg_conn, org_id, member_id, monkeypatch):
    monkeypatch.setattr(settings, "mcp_decide_enabled", True)
    _, proposal = _proposal(pg_conn, org_id, member_id)
    server = server_for(org_id, member_id)
    assert "error" in call(server, "decide_proposal", {"proposal_id": proposal, "decision": "maybe"})
    assert "error" in call(server, "decide_proposal", {"proposal_id": "not-a-uuid", "decision": "accept"})
    assert "error" in call(server, "decide_proposal", {"proposal_id": OTHER_ID, "decision": "accept"})
    changed = call(server, "decide_proposal", {"proposal_id": proposal, "decision": "accept", "expected_user_id": OTHER_ID})
    assert "changed" in changed["error"]
    assert _status(pg_conn, proposal) == "open"


def test_another_organizations_proposal_looks_like_it_does_not_exist(server_for, pg_conn, org_id, member_id,
                                                                     monkeypatch):
    monkeypatch.setattr(settings, "mcp_decide_enabled", True)
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()["id"])
    stranger = str(pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('o@example.com', 'x') RETURNING id").fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id, can_access_portfolio) VALUES (%s, %s, true)",
                    (stranger, other))
    _, proposal = _proposal(pg_conn, other, stranger)
    result = call(server_for(org_id, member_id), "decide_proposal", {"proposal_id": proposal, "decision": "accept"})
    assert result["error"] == "No such proposal in this organization."
    assert _status(pg_conn, proposal) == "open"


def test_the_workspace_says_whether_the_card_may_offer_decisions(server_for, org_id, member_id, monkeypatch):
    monkeypatch.setattr(settings, "mcp_decide_enabled", True)
    assert call(server_for(org_id, member_id), "open_ondatrace")["can_decide"] is True
    assert call(server_for(org_id, member_id, ("read", "suggest")), "open_ondatrace")["can_decide"] is False
    monkeypatch.setattr(settings, "mcp_decide_enabled", False)
    assert call(server_for(org_id, member_id), "open_ondatrace")["can_decide"] is False
