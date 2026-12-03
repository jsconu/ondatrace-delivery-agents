"""The MCP server's suggest-and-record tools: an assistant adds input, a person still decides."""
import asyncio
import json
from datetime import date, timedelta

from pmo_agents import mcp_server
from pmo_agents.mcp_server import (
    add_signal, build_server, list_projects, propose_change, rate_item, schedule_review, what_needs_attention,
)
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.portfolio_intelligence.cross_project import refresh_cross_project_findings
from pmo_agents.state_change_execution import accept_state_change_proposal


def _project(conn, org_id, name, target=None):
    return str(conn.execute(
        "INSERT INTO projects (org_id, project_name, status, target_completion_date) "
        "VALUES (%s, %s, 'finalized', %s) RETURNING id", (org_id, name, target),
    ).fetchone()["id"])


def _task(conn, project_id, title, due="2026-11-01"):
    return str(conn.execute(
        "INSERT INTO tasks (project_id, title, status, due_date) VALUES (%s, %s, 'in_progress', %s) RETURNING id",
        (project_id, title, due),
    ).fetchone()["id"])


def _finding(conn, org_id):
    source, target = _project(conn, org_id, "API Program"), _project(conn, org_id, "Customer Launch")
    conn.execute(
        "INSERT INTO project_relationships (org_id, source_project_id, target_project_id, relationship_type, "
        "description, confidence) VALUES (%s, %s, %s, 'dependency', 'Launch testing waits on the API.', 1.0)",
        (org_id, source, target),
    )
    conn.execute(
        "INSERT INTO risk_register (project_id, risk_key, risk_description, category, severity, "
        "first_detected_date, still_open, suggested_action) VALUES (%s, 'api-slip', "
        "'API delivery may slip five days.', 'schedule', 'high', CURRENT_DATE, true, 'Confirm the date.')",
        (source,),
    )
    refresh_cross_project_findings(conn, org_id)


def _limit_to(conn, org_id, user_id, project_id):
    conn.execute("UPDATE user_orgs SET can_access_portfolio = false WHERE org_id = %s AND user_id = %s",
                 (org_id, user_id))
    conn.execute("INSERT INTO project_members (project_id, user_id) VALUES (%s, %s)", (project_id, user_id))


def test_add_signal_records_shared_evidence(pg_conn, org_id, member_id):
    result = add_signal(pg_conn, org_id, member_id, "  UAT moved to Nov 15 per the client.  ", "email", "Dana")
    row = pg_conn.execute("SELECT * FROM inbox_messages WHERE id = %s", (result["signal_id"],)).fetchone()
    assert (row["source"], row["author"], row["body"]) == ("email", "Dana", "UAT moved to Nov 15 per the client.")
    assert "Everyone in the organization" in result["note"]
    assert "error" in add_signal(pg_conn, org_id, member_id, "   ")
    assert "error" in add_signal(pg_conn, org_id, member_id, "x", source="fax")
    assert "error" in add_signal(pg_conn, org_id, member_id, "x" * 20001)


def test_propose_task_change_waits_for_a_person_then_applies(pg_conn, org_id, member_id):
    project = _project(pg_conn, org_id, "Acme Rollout")
    task = _task(pg_conn, project, "Go-live")

    result = propose_change(pg_conn, org_id, member_id, "acme rollout", "due_date", "2026-11-15",
                            "Client moved UAT", task="go-live")

    assert result["proposed"] and "Nothing has changed yet" in result["note"]
    assert "from 2026-11-01 to 2026-11-15" in result["change"]
    assert str(pg_conn.execute("SELECT due_date FROM tasks WHERE id = %s", (task,)).fetchone()["due_date"]) == "2026-11-01"
    proposal = pg_conn.execute("SELECT * FROM state_change_proposals WHERE id = %s", (result["proposal_id"],)).fetchone()
    assert proposal["status"] == "open" and proposal["proposed_by"] == "assistant"
    assert proposal["rationale"] == "Suggested by member@example.com through an AI assistant: Client moved UAT"
    queue = AttentionView.for_member(pg_conn, org_id, member_id).queue(20)
    assert any(i["detail_type"] == "proposal" and str(i["id"]) == result["proposal_id"] for i in queue)
    # The same suggestion again doesn't pile up a second proposal.
    again = propose_change(pg_conn, org_id, member_id, project, "due_date", "2026-11-15", "again", task=task)
    assert again["proposal_id"] == result["proposal_id"]

    accept_state_change_proposal(pg_conn, org_id, result["proposal_id"], reviewed_by=member_id)
    assert str(pg_conn.execute("SELECT due_date FROM tasks WHERE id = %s", (task,)).fetchone()["due_date"]) == "2026-11-15"


def test_propose_project_target_date(pg_conn, org_id, member_id):
    _project(pg_conn, org_id, "Acme Rollout", target="2026-12-01")
    result = propose_change(pg_conn, org_id, member_id, "Acme Rollout", "target_completion_date", "2026-12-15", "Scope added")
    assert result["proposed"] and "from 2026-12-01 to 2026-12-15" in result["change"]


def test_propose_change_explains_bad_requests(pg_conn, org_id, member_id):
    project = _project(pg_conn, org_id, "Acme Rollout")
    _task(pg_conn, project, "Go-live")
    _task(pg_conn, project, "Training")
    _task(pg_conn, project, "Training")
    ask = lambda **kw: propose_change(pg_conn, org_id, member_id, **{
        "project": "Acme Rollout", "field": "due_date", "new_value": "2026-11-15", "reason": "why", "task": "Go-live", **kw})
    assert "No project" in ask(project="Nope")["error"]
    assert "some_tasks" in ask(task="Nope")
    assert len(ask(task="training")["tasks"]) == 2
    assert "must be one of" in ask(field="budget")["error"]
    assert "status must be one of" in ask(field="status", new_value="finished")["error"]
    assert "date like" in ask(new_value="next week")["error"]
    assert "already" in ask(new_value="2026-11-01")["error"]
    assert "reason" in ask(reason=" ")["error"]
    assert "only field" in ask(task=None)["error"]
    assert pg_conn.execute("SELECT count(*) AS n FROM state_change_proposals WHERE org_id = %s", (org_id,)).fetchone()["n"] == 0


def test_a_member_limited_to_some_projects_reads_and_proposes_only_for_those(pg_conn, org_id, member_id):
    mine, other = _project(pg_conn, org_id, "Mine"), _project(pg_conn, org_id, "Other")
    _task(pg_conn, other, "Go-live")
    _limit_to(pg_conn, org_id, member_id, mine)
    assert [p["name"] for p in list_projects(pg_conn, org_id, member_id)["projects"]] == ["Mine"]
    assert "No project" in propose_change(pg_conn, org_id, member_id, "Other", "due_date", "2026-11-15", "r",
                                          task="Go-live")["error"]


def test_rate_item_and_report_a_problem(pg_conn, org_id, member_id):
    _finding(pg_conn, org_id)
    pg_conn.execute("UPDATE user_orgs SET attention_calibration_enabled = true WHERE user_id = %s", (member_id,))
    item = what_needs_attention(pg_conn, org_id, member_id)["items"][0]

    result = rate_item(pg_conn, org_id, member_id, item["item_type"], item["item_id"], False,
                       "missing_context", "The API date already moved.")

    assert result == {"rating_saved": True, "problem_reported": "It's missing context"}
    assert pg_conn.execute("SELECT usefulness FROM attention_feedback WHERE user_id = %s", (member_id,)).fetchone()["usefulness"] == -1
    report = pg_conn.execute("SELECT * FROM result_feedback WHERE org_id = %s", (org_id,)).fetchone()
    assert (report["reason"], report["note"], report["user_email"]) == (
        "missing_context", "The API date already moved.", "member@example.com")
    assert "error" in rate_item(pg_conn, org_id, member_id, "finding", item["item_id"], True, "rude")
    assert "error" in rate_item(pg_conn, org_id, member_id, "finding", "not-an-id", True)


def test_rating_is_skipped_when_personal_learning_is_off(pg_conn, org_id, member_id):
    _finding(pg_conn, org_id)
    pg_conn.execute("UPDATE user_orgs SET attention_calibration_enabled = false WHERE user_id = %s", (member_id,))
    item = what_needs_attention(pg_conn, org_id, member_id)["items"][0]
    result = rate_item(pg_conn, org_id, member_id, item["item_type"], item["item_id"], True)
    assert result["rating_saved"] is False and "switched off" in result["rating_note"]


def test_hidden_items_cant_be_rated_or_scheduled(pg_conn, org_id, member_id):
    _finding(pg_conn, org_id)
    item = what_needs_attention(pg_conn, org_id, member_id)["items"][0]
    keep = _project(pg_conn, org_id, "Unrelated")
    _limit_to(pg_conn, org_id, member_id, keep)
    assert "No such item" in rate_item(pg_conn, org_id, member_id, item["item_type"], item["item_id"], True)["error"]
    later = (date.today() + timedelta(days=7)).isoformat()
    assert "error" in schedule_review(pg_conn, org_id, member_id, item["item_type"], item["item_id"], later, "check")


def test_schedule_review(pg_conn, org_id, member_id):
    _finding(pg_conn, org_id)
    item = what_needs_attention(pg_conn, org_id, member_id)["items"][0]
    later = (date.today() + timedelta(days=7)).isoformat()
    result = schedule_review(pg_conn, org_id, member_id, item["item_type"], item["item_id"], later, "Check the API date")
    assert result["scheduled"] and result["review_at"].startswith(later)
    assert "error" in schedule_review(pg_conn, org_id, member_id, item["item_type"], item["item_id"], "2020-01-01", "late")
    assert "error" in schedule_review(pg_conn, org_id, member_id, item["item_type"], item["item_id"], "soon", "x")


def test_writes_are_capped_per_hour(pg_conn, org_id, member_id, monkeypatch):
    from contextlib import contextmanager

    @contextmanager
    def connect():
        yield pg_conn

    monkeypatch.setattr(mcp_server, "WRITES_PER_HOUR", 2)
    server = build_server(org_id, member_id, connect=connect)

    def call(text):
        result = asyncio.run(server.call_tool("add_signal", {"text": text}))
        return json.loads(result.content[0].text)

    assert call("one")["added"] and call("two")["added"]
    assert "2 changes per hour" in call("three")["error"]
