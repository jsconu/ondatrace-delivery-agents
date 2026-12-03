"""Pilot spec (docs/pilot-spec.md): leaders see takeaways, never quotes, from a project manager's own
meetings and email when a project team member took part, the source is matched to the project, the
PM's choice allows it and nothing sensitive is quoted. Otherwise the PM shares or keeps it."""

import json
from datetime import datetime, timezone

import pytest

from pmo_agents import leader_sharing
from pmo_agents.meeting_agent.tools import stage_meeting, set_meeting_analysis_enabled
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.portfolio_intelligence import item_actions
from pmo_agents.state_change_proposals import create_state_change_proposal
from tests.fixtures.portfolio_fixtures import seed_project

QUOTE = "Vendor said on the call they slip delivery two weeks"


def _user(conn, org_id, email, role=None):
    uid = str(conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)).fetchone()["id"])
    conn.execute("INSERT INTO user_orgs (user_id, org_id, work_role) VALUES (%s, %s, %s)", (uid, org_id, role))
    return uid


@pytest.fixture()
def team(pg_conn, org_id):
    project = seed_project(pg_conn, org_id, "Atlas")
    people = {"pm": _user(pg_conn, org_id, "pm@acme.com", "project_manager"),
              "leader": _user(pg_conn, org_id, "lead@acme.com", "leader"),
              "dev": _user(pg_conn, org_id, "dev@acme.com", "project_manager"),
              "other": _user(pg_conn, org_id, "other@acme.com", "project_manager")}
    for who, role in (("pm", "manager"), ("dev", "member")):
        pg_conn.execute("INSERT INTO project_members (project_id, user_id, role) VALUES (%s, %s, %s)",
                        (project, people[who], role))
    set_meeting_analysis_enabled(pg_conn, org_id, True)
    return {"project": project, **people}


def _meeting(conn, org_id, team, attendees, excerpt=QUOTE):
    mid = stage_meeting(conn, org_id, "zoom", "Atlas weekly", f"Dana: {excerpt}.", external_id=excerpt[:20] + str(len(attendees)),
                        occurred_at=datetime(2026, 10, 12, tzinfo=timezone.utc),
                        attendees=[{"name": a, "email": a} for a in attendees], owner_user_id=team["pm"])
    conn.execute("UPDATE meeting_records SET project_id = %s WHERE id = %s", (team["project"], mid))
    proposal = create_state_change_proposal(
        conn, org_id=org_id, project_id=team["project"], target_type="risk", field_name="create",
        proposed_value={"description": "Vendor delivery slips two weeks", "severity": "high"},
        rationale="Said in the weekly", evidence_refs=[{"meeting_id": mid, "excerpt": excerpt}])
    return mid, proposal


def _view(conn, org_id, who):
    return AttentionView(conn, org_id, who)


def test_a_leader_sees_the_takeaway_of_a_team_meeting_but_never_the_quote(pg_conn, org_id, team):
    _, proposal = _meeting(pg_conn, org_id, team, ["pm@acme.com", "dev@acme.com"])
    seen = _view(pg_conn, org_id, team["leader"]).item("proposal", proposal)
    assert seen is not None and seen["takeaway_only"] and seen["headline"]
    assert QUOTE not in json.dumps([e.get("text") for e in seen["evidence"]] + [e.get("excerpt") for e in seen["evidence"]])
    assert all(e["restricted"] for e in seen["evidence"])
    own = _view(pg_conn, org_id, team["pm"]).item("proposal", proposal)
    assert own["shared_with_leaders"] and not own["takeaway_only"] and not own["can_share"]
    assert _view(pg_conn, org_id, team["other"]).item("proposal", proposal) is None   # not a leader


def test_without_a_team_member_it_waits_for_the_pm_to_share(pg_conn, org_id, team):
    meeting, proposal = _meeting(pg_conn, org_id, team, ["pm@acme.com", "stranger@elsewhere.com"])
    assert _view(pg_conn, org_id, team["leader"]).item("proposal", proposal) is None
    assert _view(pg_conn, org_id, team["pm"]).item("proposal", proposal)["can_share"]
    leader_sharing.decide(pg_conn, org_id, team["pm"], meeting_ids=[meeting], share=True)
    assert _view(pg_conn, org_id, team["leader"]).item("proposal", proposal)["takeaway_only"]
    leader_sharing.decide(pg_conn, org_id, team["pm"], meeting_ids=[meeting], share=False)
    assert _view(pg_conn, org_id, team["leader"]).item("proposal", proposal) is None


def test_ask_me_first_holds_back_even_a_team_meeting(pg_conn, org_id, team):
    leader_sharing.set_preference(pg_conn, org_id, team["pm"], "meetings", leader_sharing.ASK)
    _, proposal = _meeting(pg_conn, org_id, team, ["pm@acme.com", "dev@acme.com"])
    assert _view(pg_conn, org_id, team["leader"]).item("proposal", proposal) is None


def test_sensitive_content_never_reaches_a_leader_even_when_shared(pg_conn, org_id, team):
    meeting, proposal = _meeting(pg_conn, org_id, team, ["pm@acme.com", "dev@acme.com"],
                                 excerpt="Dana is having surgery next week so she is out")
    leader_sharing.decide(pg_conn, org_id, team["pm"], meeting_ids=[meeting], share=True)
    assert _view(pg_conn, org_id, team["leader"]).item("proposal", proposal) is None


def test_a_meeting_whose_owner_left_is_never_widened(pg_conn, org_id, team):
    _, proposal = _meeting(pg_conn, org_id, team, ["pm@acme.com", "dev@acme.com"])
    pg_conn.execute("DELETE FROM user_orgs WHERE org_id = %s AND user_id = %s", (org_id, team["pm"]))
    assert _view(pg_conn, org_id, team["leader"]).item("proposal", proposal) is None


def test_email_from_a_team_member_about_the_project_is_shared(pg_conn, org_id, team):
    def email(author):
        mid = str(pg_conn.execute(
            "INSERT INTO inbox_messages (org_id, source, author, body, is_personal, owner_user_id) "
            "VALUES (%s, 'microsoft_email', %s, %s, true, %s) RETURNING id",
            (org_id, author, QUOTE, team["pm"])).fetchone()["id"])
        pg_conn.execute("INSERT INTO project_evidence_links (project_id, inbox_message_id, link_type) "
                        "VALUES (%s, %s, 'discovery')", (team["project"], mid))
        return mid
    from_team, from_outside = email("Dev <dev@acme.com>"), email("someone@vendor.com")
    assert leader_sharing.shared_messages(pg_conn, org_id, [from_team, from_outside]) == {from_team}
    unmatched = str(pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, is_personal, owner_user_id) "
        "VALUES (%s, 'microsoft_email', 'dev@acme.com', 'lunch?', true, %s) RETURNING id",
        (org_id, team["pm"])).fetchone()["id"])
    assert leader_sharing.shared_messages(pg_conn, org_id, [unmatched]) == set()   # not about a project


def test_a_dispute_needs_a_reason_and_stops_until_resolved(pg_conn, org_id, team):
    _, proposal = _meeting(pg_conn, org_id, team, ["pm@acme.com", "dev@acme.com"])
    with pytest.raises(ValueError):
        item_actions.record(pg_conn, org_id, "proposal", proposal, team["leader"], "dispute", "")
    item_actions.record(pg_conn, org_id, "proposal", proposal, team["leader"], "dispute", "Vendor confirmed the date")
    assert item_actions.disputed(pg_conn, org_id, "proposal", [proposal]) == {proposal}
    item_actions.record(pg_conn, org_id, "proposal", proposal, team["pm"], "resolve_dispute")
    assert item_actions.disputed(pg_conn, org_id, "proposal", [proposal]) == set()
    pm_view = _view(pg_conn, org_id, team["pm"])
    heard = item_actions.from_others(pg_conn, org_id, team["pm"], pm_view.can_see)
    assert [a["action"] for a in heard] == ["dispute"] and heard[0]["reason"] == "Vendor confirmed the date"
    assert item_actions.leads_without_managing(pg_conn, org_id, team["leader"], [team["project"]])
    assert not item_actions.leads_without_managing(pg_conn, org_id, team["pm"], [team["project"]])


def test_the_sensitive_filter_holds_on_its_test_set():
    from pathlib import Path
    cases = json.loads((Path(__file__).parent / "data" / "sensitive_examples.json").read_text(encoding="utf-8"))
    assert [t for c, t in cases["sensitive"] if leader_sharing.sensitive(t) != c] == []
    assert [t for t in cases["project"] if leader_sharing.sensitive(t)] == []


def test_an_email_the_pm_sent_to_a_team_member_is_shared(pg_conn, org_id, team):
    from pmo_agents.connectors.base import ExternalComm
    from pmo_agents.connectors.tools import insert_inbox_message_from_external
    def sent(to):
        mid = insert_inbox_message_from_external(
            pg_conn, org_id, "conn-1", "microsoft_email",
            ExternalComm(f"m-{to}", "pm@acme.com", QUOTE, datetime(2026, 10, 12, tzinfo=timezone.utc), participants=(to,)),
            owner_user_id=team["pm"])
        pg_conn.execute("INSERT INTO project_evidence_links (project_id, inbox_message_id, link_type) "
                        "VALUES (%s, %s, 'discovery')", (team["project"], mid))
        return mid
    to_team, to_vendor = sent("Dev@Acme.com"), sent("sales@vendor.com")
    assert leader_sharing.shared_messages(pg_conn, org_id, [to_team, to_vendor]) == {to_team}


def test_a_takeaway_that_repeats_the_quote_is_reworded_for_leaders(pg_conn, org_id, team):
    mid = stage_meeting(pg_conn, org_id, "zoom", "Atlas weekly", f"Dana: {QUOTE}.", external_id="verbatim",
                        occurred_at=datetime(2026, 10, 12, tzinfo=timezone.utc),
                        attendees=[{"name": "d", "email": "dev@acme.com"}], owner_user_id=team["pm"])
    pg_conn.execute("UPDATE meeting_records SET project_id = %s WHERE id = %s", (team["project"], mid))
    proposal = create_state_change_proposal(
        pg_conn, org_id=org_id, project_id=team["project"], target_type="risk", field_name="create",
        proposed_value={"description": QUOTE, "severity": "high"}, rationale=QUOTE,
        evidence_refs=[{"meeting_id": mid, "excerpt": QUOTE}])
    seen = _view(pg_conn, org_id, team["leader"]).item("proposal", proposal)
    assert seen and QUOTE.lower() not in json.dumps(seen, default=str).lower()
    assert _view(pg_conn, org_id, team["pm"]).item("proposal", proposal)["headline"]   # the PM's own view is untouched
    assert leader_sharing.repeats_source("so the vendor said on the call they slip delivery", [QUOTE])
    assert not leader_sharing.repeats_source("Vendor delivery may slip", [QUOTE])
