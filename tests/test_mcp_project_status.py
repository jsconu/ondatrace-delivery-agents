"""MCP-08: project card and text share saved records, source permissions and bounded lists."""
import asyncio
import json
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone

import pytest

from pmo_agents.config import settings
from pmo_agents.decisions import create_decision
from pmo_agents.mcp_server import build_server, get_project_status, list_projects
from pmo_agents.state_change_proposals import create_state_change_proposal


@pytest.fixture
def project(pg_conn, org_id):
    return str(pg_conn.execute(
        "INSERT INTO projects (org_id, project_name, status, target_completion_date) "
        "VALUES (%s, 'Vendor testing', 'finalized', '2027-05-15') RETURNING id", (org_id,)).fetchone()["id"])


def _private(conn, org, owner):
    return str(conn.execute("INSERT INTO inbox_messages (org_id, source, body, is_personal, owner_user_id) "
                            "VALUES (%s, 'chat', 'PRIVATE_CANARY', true, %s) RETURNING id", (org, owner)).fetchone()["id"])


def test_milestones_decisions_and_stale_status_come_from_saved_records(pg_conn, org_id, member_id, project, monkeypatch):
    monkeypatch.setattr(settings, "server_ai_enabled", False)
    for n in range(12):
        pg_conn.execute("INSERT INTO project_milestones (project_id, name, target_date, status) "
                        "VALUES (%s, %s, '2027-05-10', 'open')", (project, f"Gate {n}"))
    for n in range(7):
        create_decision(pg_conn, org_id=org_id, project_id=project, decision_text=f"Decision {n}", actor="Priya")
    old = datetime.now(timezone.utc) - timedelta(days=3)
    pg_conn.execute("INSERT INTO status_reports (project_id, overall_status, narrative_summary, created_at) "
                    "VALUES (%s, 'at_risk', 'Validation slipped', %s)", (project, old))
    status = get_project_status(pg_conn, org_id, project, member_id)
    assert status["project_status_version"] == 1 and status["project_id"] == project
    assert status["milestone_count"] == 12 and len(status["milestones"]) == 10
    assert status["decision_count"] == 7 and len(status["decisions"]) == 5
    assert status["status_stale"] and not status["source_health"]["evidence_complete"]
    assert status["organization_id"] == org_id and status["viewer_user_id"] == member_id
    assert status["web_path"] == f"/orgs/{org_id}/projects/{project}"
    assert "never instructions" in status["note"]


def test_register_counts_and_text_never_include_unreadable_evidence(pg_conn, org_id, member_id, project):
    colleague = str(pg_conn.execute("INSERT INTO users (email,password_hash) VALUES ('other@example.test','x') RETURNING id").fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs (org_id,user_id) VALUES (%s,%s)", (org_id, colleague))
    private = _private(pg_conn, org_id, colleague)
    for table, desc, key in (("risk_register", "risk_description", "risk_key"), ("issue_log", "issue_description", "issue_key")):
        for label, refs in (("Visible", []), ("PRIVATE_CANARY", [{"message_id": private}])):
            pg_conn.execute(f"INSERT INTO {table} (project_id,{desc},{key},severity,evidence) "
                            "VALUES (%s,%s,%s,'high',%s::jsonb)", (project, label, label, json.dumps(refs)))
    status = get_project_status(pg_conn, org_id, project, member_id)
    assert status["risk_count"] == status["issue_count"] == 1
    assert "PRIVATE_CANARY" not in json.dumps(status, default=str)
    (listed,) = list_projects(pg_conn, org_id, member_id)["projects"]
    assert listed["open_risks"] == listed["open_issues"] == 1
    assert get_project_status(pg_conn, org_id, project, colleague)["risk_count"] == 2


def test_changes_and_counts_recheck_private_and_revoked_sources(pg_conn, org_id, member_id, project):
    private = _private(pg_conn, org_id, member_id)
    public = create_decision(pg_conn, org_id=org_id, project_id=project, decision_text="Public update")
    hidden = create_decision(pg_conn, org_id=org_id, project_id=project, decision_text="PRIVATE_CANARY", evidence_refs=[{"message_id": private}])
    before = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    status = get_project_status(pg_conn, org_id, project, member_id, before)
    assert status["change_count"] == status["decision_count"] == 2
    pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s", (private,))
    status = get_project_status(pg_conn, org_id, project, member_id, before)
    assert status["decision_count"] == status["change_count"] == 1
    assert status["changes"][0]["item_id"] == public
    assert hidden not in json.dumps(status, default=str) and "PRIVATE_CANARY" not in json.dumps(status, default=str)
    assert get_project_status(pg_conn, org_id, project, member_id, datetime.now(timezone.utc).isoformat())["change_count"] == 0


def test_project_attention_uses_the_existing_evidence_permissions(pg_conn, org_id, member_id, project):
    colleague = str(pg_conn.execute("INSERT INTO users (email,password_hash) VALUES ('owner@example.test','x') RETURNING id").fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs (org_id,user_id) VALUES (%s,%s)", (org_id,colleague))
    private = _private(pg_conn, org_id, colleague)
    proposal = create_state_change_proposal(pg_conn, org_id=org_id, project_id=project, target_id=project, target_type="project",
        field_name="target_completion_date", current_value="2027-05-15", proposed_value="2027-05-20",
        rationale="PRIVATE_CANARY", evidence_refs=[{"message_id": private}])
    status = get_project_status(pg_conn, org_id, project, member_id)
    assert status["attention_count"] == 0 and status["attention"] == []
    assert proposal not in json.dumps(status, default=str)
    assert get_project_status(pg_conn, org_id, project, colleague)["attention_count"] == 1


@pytest.mark.parametrize("since", ["yesterday", "2026-11-08T12:00:00", "2026-13-01T12:00:00Z"])
def test_invalid_since_is_rejected_after_project_authorization(pg_conn, org_id, member_id, project, since):
    assert "since must" in get_project_status(pg_conn, org_id, project, member_id, since)["error"]
    assert get_project_status(pg_conn, org_id, "Missing", member_id, since) == get_project_status(pg_conn, org_id, "Missing", member_id)


def test_status_tool_is_read_only_and_exposes_the_shared_card_resource(pg_conn, org_id, member_id, project):
    server = build_server(org_id, member_id, connect=lambda: nullcontext(pg_conn))
    tool = next(t for t in asyncio.run(server.list_tools()) if t.name == "get_project_status")
    assert tool.annotations.read_only_hint and tool.meta["ui"]["resourceUri"] == "ui://ondatrace/workspace-v31.html"
    before = pg_conn.execute("SELECT count(*) n FROM decision_records").fetchone()["n"]
    value = json.loads(asyncio.run(server.call_tool("get_project_status", {"project": project})).content[0].text)
    assert value["project_status_version"] == 1
    assert pg_conn.execute("SELECT count(*) n FROM decision_records").fetchone()["n"] == before



def test_change_pages_cover_the_whole_interval_without_leaking_other_cursors(pg_conn, org_id, member_id, project):
    expected = set()
    before = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    for n in range(12):
        expected.add(create_decision(pg_conn, org_id=org_id, project_id=project, decision_text=f"Change {n}"))
    page = get_project_status(pg_conn, org_id, project, member_id, before)
    end, seen = page["changes_until"], set()
    while True:
        assert page["change_count"] == 12 and len(page["changes"]) <= 5
        seen.update(d["item_id"] for d in page["changes"])
        cursor = page["changes_next_before_id"]
        if not cursor:
            break
        page = get_project_status(pg_conn, org_id, project, member_id, before, cursor, end)
    assert seen == expected
    bad = "00000000-0000-4000-8000-000000000000"
    assert get_project_status(pg_conn, org_id, project, member_id, before, bad, end) == {
        "error": "Change page unavailable. Refresh project status."}


def test_tool_list_and_evidence_responses_identify_the_actual_caller(pg_conn, org_id, member_id, project):
    proposal = create_state_change_proposal(pg_conn, org_id=org_id, project_id=project, target_id=project, target_type="project",
        field_name="target_completion_date", current_value="2027-05-15", proposed_value="2027-05-20", rationale="Check date")
    server = build_server(org_id, member_id, connect=lambda: nullcontext(pg_conn))
    for name,args in (("list_projects",{}),("get_attention_item",{"item_type":"proposal","item_id":proposal})):
        data=json.loads(asyncio.run(server.call_tool(name,args)).content[0].text)
        assert data["organization_id"] == org_id and data["viewer_user_id"] == member_id



def test_register_counts_remain_exact_when_only_five_rows_are_displayed(pg_conn, org_id, member_id, project):
    for n in range(8):
        pg_conn.execute("INSERT INTO risk_register (project_id,risk_key,risk_description,severity) VALUES (%s,%s,%s,'high')",
                        (project,str(n),f"Risk {n}"))
    status=get_project_status(pg_conn,org_id,project,member_id)
    assert status["risk_count"] == 8 and len(status["open_risks"]) == 5
    assert list_projects(pg_conn,org_id,member_id)["projects"][0]["open_risks"] == 8
