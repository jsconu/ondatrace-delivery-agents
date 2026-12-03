"""Offline pilot rehearsal across MCP triage, human approval, shared reviews and support.

All data is fictional and rolled back by pg_conn. No model, email or customer host is used.
"""
import asyncio
import json
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from pmo_agents import portfolio_reviews, support_cases
from pmo_agents.config import settings
from pmo_agents.llm_client import ClaudeClient
from pmo_agents.llm_router import OpenAIClient
from pmo_agents.mcp_server import build_server
from pmo_agents.state_change_execution import accept_state_change_proposal


@pytest.mark.parametrize('source_kind',['inbox','meeting'])
def test_two_pm_handoff_and_unanswered_support_with_server_ai_off(pg_conn, org_id, member_id, monkeypatch, source_kind):
    def forbidden(*args, **kwargs):
        raise AssertionError("Pilot rehearsal must not call a model or send real email")
    monkeypatch.setattr(settings, "server_ai_enabled", False)
    monkeypatch.setattr(ClaudeClient, "send", forbidden)
    monkeypatch.setattr(OpenAIClient, "send", forbidden)
    pg_conn.execute("UPDATE user_orgs SET can_access_portfolio=true WHERE org_id=%s AND user_id=%s", (org_id, member_id))
    second = str(pg_conn.execute("INSERT INTO users(email,password_hash) VALUES (%s,'x') RETURNING id",
        (str(uuid4())+"@example.com",)).fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs(org_id,user_id,can_access_portfolio) VALUES (%s,%s,true)", (org_id, second))
    pid = str(pg_conn.execute("INSERT INTO projects(org_id,project_name,status,target_completion_date) "
        "VALUES (%s,'Fictional vendor launch','finalized','2027-05-01') RETURNING id", (org_id,)).fetchone()["id"])
    body = "Discussion. " * 1200 + "Testing moves to May 15."
    if source_kind=='meeting':
        from pmo_agents.meeting_agent.tools import stage_meeting
        pg_conn.execute('UPDATE orgs SET meeting_analysis_enabled=true WHERE id=%s',(org_id,))
        source=stage_meeting(pg_conn,org_id,'manual','Fictional steering',body)
    else:
        source = str(pg_conn.execute("INSERT INTO inbox_messages(org_id,source,body) VALUES (%s,'chat',%s) RETURNING id",
            (org_id, body)).fetchone()["id"])
    app = build_server(org_id, member_id, connect=lambda:nullcontext(pg_conn))

    def call(server, name, **args):
        result = json.loads(asyncio.run(server.call_tool(name, args)).content[0].text)
        assert "error" not in result, result
        return result

    item = call(app, "claim_triage_updates", request_id=str(uuid4()), limit=1,source_kind=source_kind)["items"][0]
    assert item['meeting_id' if source_kind=='meeting' else 'message_id'] == source and item["chunk"]["count"] == 2
    incomplete = json.loads(asyncio.run(app.call_tool("submit_triage_result", {
        "lease_id":item["lease_id"], "request_id":str(uuid4()), "source_revision":item["source_revision"],
        "outcome":"no_supported_change", "reason":"Incomplete attempt."})).content[0].text)
    assert "Fetch every" in incomplete["error"]
    call(app, "read_triage_chunk", lease_id=item["lease_id"], source_revision=item["source_revision"], chunk_index=1)
    changes = [{"project_id":pid, "field":"target_completion_date", "current_value":"2027-05-01",
        "new_value":"2027-05-15", "reason":"Review the vendor testing window.", "quote":"Testing moves to May 15."}]
    args = dict(lease_id=item["lease_id"], request_id=str(uuid4()), source_revision=item["source_revision"],
        outcome="proposals", reason="Reviewed both chunks and reconciled the update.", proposals=changes)
    result = call(app, "submit_triage_result", **args)
    assert call(app, "submit_triage_result", **args) == result
    if source_kind=='meeting':
        assert pg_conn.execute('SELECT transcript_text FROM meeting_records WHERE id=%s',(source,)).fetchone()['transcript_text'] is None
    assert pg_conn.execute("SELECT target_completion_date::text AS value FROM projects WHERE id=%s", (pid,)).fetchone()["value"] == "2027-05-01"
    # This is the human web/domain step; there is intentionally no MCP approval/publication tool.
    assert accept_state_change_proposal(pg_conn, org_id, result["proposal_ids"][0],
        reviewed_by="Priya", accepted_by_user_id=member_id)["applied"]
    now = datetime.now(timezone.utc)
    draft = call(app, "prepare_portfolio_review", request_id=str(uuid4()),
        period_start=(now.date()-timedelta(days=1)).isoformat(), period_end=(now.date()+timedelta(days=1)).isoformat())
    saved = portfolio_reviews.publish(pg_conn, org_id, member_id, draft["id"], draft["snapshot_hash"], str(uuid4()), confirmed=True)
    fresh = build_server(org_id, second, connect=lambda:nullcontext(pg_conn))
    reopened = call(fresh, "get_portfolio_review", review_id=saved["id"])
    assert reopened["id"] == saved["id"] and reopened["snapshot_hash"] == saved["snapshot_hash"]
    assert reopened["snapshot"]["decisions"][0]["actor"] == "Priya"
    pg_conn.execute("UPDATE projects SET target_completion_date='2027-05-18' WHERE id=%s", (pid,))
    assert call(fresh, "get_portfolio_review", review_id=saved["id"])["snapshot"]["projects"][0]["target_completion_date"] == "2027-05-15"
    case_args = dict(summary="Fictional support rehearsal", description="Cannot reopen a review. No sensitive data.", request_id=str(uuid4()))
    case = call(app, "create_support_case", **case_args)
    assert call(app, "create_support_case", **case_args)["id"] == case["id"]
    assert support_cases.get_mine(pg_conn, org_id, second, case["id"]) is None
    created = datetime.fromisoformat(case["created_at"])
    deadline = datetime.fromisoformat(case["response_due_at"])
    assert deadline - created == timedelta(hours=24)
    support_cases.customer_reply(pg_conn, org_id, member_id, case["id"], "More fictional detail.", str(uuid4()), now=created+timedelta(hours=1))
    support_cases.queue_alerts(pg_conn, now=deadline)
    current = support_cases.get_mine(pg_conn, org_id, member_id, case["id"])
    assert current["response_due_at"] == deadline and current["first_human_response_at"] is None
    assert pg_conn.execute("SELECT count(*) AS n FROM support_case_alerts WHERE case_id=%s", (case["id"],)).fetchone()["n"] > 0
    pg_conn.execute("DELETE FROM user_orgs WHERE org_id=%s AND user_id=%s", (org_id, second))
    denied = json.loads(asyncio.run(fresh.call_tool("get_portfolio_review", {"review_id":saved["id"]})).content[0].text)
    assert "error" in denied
