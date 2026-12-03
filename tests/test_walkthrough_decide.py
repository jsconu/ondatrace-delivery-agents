"""Approve from the card, end to end, on the fictional walkthrough organization: the decision is saved, attributed to the
person who pressed the button, and still right after a refresh and for a colleague. "Buttons visible in real Claude" is a
separate, manual check (docs/implementation/walkthrough-observation-sheet.md)."""
import asyncio
import json
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import seed_walkthrough_org as walkthrough  # noqa: E402

from pmo_agents.config import settings  # noqa: E402
from pmo_agents.mcp_server import build_server  # noqa: E402


@pytest.fixture
def setup(pg_conn, monkeypatch):
    monkeypatch.setattr(settings, "mcp_quota_enabled", False)
    monkeypatch.setattr(settings, "mcp_decide_enabled", True)
    for email in ("priya.walkthrough@example.com", "marcus.walkthrough@example.com"):
        pg_conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x')", (email,))
    made = walkthrough.seed(pg_conn, ["priya.walkthrough@example.com", "marcus.walkthrough@example.com"])
    proposal = walkthrough.add_proposal(pg_conn, made["org_id"])

    @contextmanager
    def connect():
        yield pg_conn

    def as_person(member, scopes=("read", "suggest", "decide")):
        return build_server(connect=connect, identity=lambda: (made["org_id"], member, frozenset(scopes)))

    return made, proposal, as_person


def _call(server, tool, arguments=None):
    return json.loads(asyncio.run(server.call_tool(tool, arguments or {})).content[0].text)


def _today(server):
    return {i["item_id"] for i in _call(server, "open_ondatrace")["attention"]["items"]}


def test_an_approval_is_saved_attributed_and_still_right_after_refresh(pg_conn, setup):
    made, proposal, as_person = setup
    org, (priya, marcus) = made["org_id"], made["members"]
    card = as_person(priya)
    before = _today(card)
    assert proposal in before and len(before) == 4

    outcome = _call(card, "decide_proposal", {"proposal_id": proposal, "decision": "accept",
                                              "expected_org_id": org, "expected_user_id": priya})
    assert outcome["status"] == "accepted" and outcome["applied"] is True

    saved = pg_conn.execute("SELECT status, reviewed_by, proposed_value FROM state_change_proposals "
                            "WHERE id = %s", (proposal,)).fetchone()
    assert saved["status"] == "accepted"
    assert saved["reviewed_by"] == "priya.walkthrough@example.com"
    target = pg_conn.execute("SELECT target_completion_date FROM projects WHERE id = %s",
                             (made["projects"][walkthrough.PORTAL],)).fetchone()["target_completion_date"]
    assert str(target) == json.loads(json.dumps(saved["proposed_value"]))
    decision = pg_conn.execute("SELECT actor FROM decision_records WHERE org_id = %s AND decision_key = %s",
                               (org, f"applied:{proposal}")).fetchone()
    assert decision["actor"] == "priya.walkthrough@example.com"
    audit = pg_conn.execute("SELECT user_id, outcome FROM mcp_audit_events WHERE org_id = %s AND tool = 'decide_proposal'",
                            (org,)).fetchall()
    assert [(str(a["user_id"]), a["outcome"]) for a in audit] == [(priya, "success")]

    # A refresh of the card, and a colleague's card, no longer offer it; the three walkthrough items are untouched.
    after, colleague = _today(card), _today(as_person(marcus))
    assert proposal not in after and proposal not in colleague
    assert before - {proposal} <= after and after == colleague


def test_a_retry_or_a_second_press_records_nothing_new(pg_conn, setup):
    made, proposal, as_person = setup
    org, (priya, marcus) = made["org_id"], made["members"]
    args = {"proposal_id": proposal, "decision": "accept", "expected_org_id": org, "expected_user_id": priya}
    _call(as_person(priya), "decide_proposal", args)
    again = _call(as_person(priya), "decide_proposal", args)
    assert again.get("duplicate") is True or "already decided" in again.get("error", "")
    late = _call(as_person(marcus), "decide_proposal", {**args, "expected_user_id": marcus, "decision": "reject"})
    assert "already decided" in late["error"]
    assert pg_conn.execute("SELECT count(*) AS n FROM decision_records WHERE org_id = %s AND decision_key = %s",
                           (org, f"applied:{proposal}")).fetchone()["n"] == 1
    assert pg_conn.execute("SELECT status FROM state_change_proposals WHERE id = %s", (proposal,)).fetchone()["status"] == "accepted"


def test_without_the_decide_permission_nothing_is_decided(pg_conn, setup):
    made, proposal, as_person = setup
    org, (priya, _) = made["org_id"], made["members"]
    refused = _call(as_person(priya, ("read", "suggest")), "decide_proposal",
                    {"proposal_id": proposal, "decision": "accept", "expected_org_id": org, "expected_user_id": priya})
    assert "permission" in refused["error"]
    assert pg_conn.execute("SELECT status FROM state_change_proposals WHERE id = %s", (proposal,)).fetchone()["status"] == "open"

def test_manager_forecast_preview_save_and_revocation(pg_conn, setup):
    from uuid import uuid4
    made, proposal, as_person = setup
    org, (pm, _) = made["org_id"], made["members"]
    project = made["projects"][walkthrough.PORTAL]
    server = as_person(pm)
    old = _call(server, "get_project_status", {"project": project})["target_completion_date"]
    args = dict(project_id=project, current_date=old, new_date="2028-05-01", mode="preview",
                expected_org_id=org, expected_user_id=pm)
    assert "impact" in _call(server, "forecast_date", args)
    args.update(mode="save", request_id=str(uuid4()))
    assert "error" in _call(as_person(pm, ("read","suggest")), "forecast_date", args)
    assert "error" in _call(server, "forecast_date", {**args, "current_date":"2000-01-01"})
    result = _call(server, "forecast_date", args)
    assert result["changed_by"] == "priya.walkthrough@example.com"
    assert _call(server, "forecast_date", args)["duplicate"]
    assert _call(server, "get_project_status", {"project":project})["target_completion_date"] == "2028-05-01"
    pg_conn.execute("UPDATE project_members SET role='member' WHERE project_id=%s AND user_id=%s", (project,pm))
    assert "error" in _call(server,"forecast_date",{**args,"current_date":"2028-05-01","new_date":"2028-06-01","request_id":str(uuid4())})
    assert "error" in _call(server,"decide_proposal",dict(proposal_id=proposal,decision="accept",expected_org_id=org,expected_user_id=pm))


def test_date_check_is_assigned_once_only_to_a_reader(pg_conn, setup):
    from datetime import date, timedelta
    from uuid import uuid4
    made, _, as_person = setup
    org, (pm, recipient) = made["org_id"], made["members"]
    server = as_person(pm)
    finding = next(i for i in _call(server,"what_needs_attention")["items"] if i["kind"] == "outcome_follow_up")
    read = dict(item_type="finding",item_id=finding["item_id"],card_actions="schedule")
    assert recipient in [p["id"] for p in _call(server,"get_attention_item",read)["date_check"]["recipients"]]
    args = dict(finding_id=finding["item_id"], recipient_id=recipient, review_on=(date.today()+timedelta(days=1)).isoformat(),
                question="Can you verify the date in Jira?",request_id=str(uuid4()),expected_org_id=org,expected_user_id=pm)
    assert "error" in _call(as_person(pm, ("read",)), "request_date_check", args)
    assert "error" in _call(server,"request_date_check",{**args,"recipient_id":str(uuid4())})
    first = _call(server,"request_date_check",args)
    assert _call(server,"request_date_check",args)["review_id"] == first["review_id"]
    assert _call(as_person(recipient),"get_attention_item",read)["date_check"]["state"] == "assigned"

def test_decide_allowlist_holds_even_with_manager_role_and_granted_scope(pg_conn, setup, monkeypatch):
    made, proposal, as_person = setup
    pm=made["members"][0]
    monkeypatch.setattr(settings, "mcp_decide_org_ids", "00000000-0000-4000-8000-000000000000")
    server=as_person(pm)
    assert _call(server,"open_ondatrace")["can_decide"] is False
    args=dict(expected_org_id=made["org_id"],expected_user_id=pm)
    assert "error" in _call(server,"decide_proposal",{**args,"proposal_id":proposal,"decision":"accept"})
    assert "error" in _call(server,"send_followup_message",{**args,"draft_id":proposal})
