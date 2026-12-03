"""The weekly status draft and the leader's portfolio summary (pmo_agents/weekly_status.py): confirmed
items only, disputes held back, no quotes, and a separate "not yet confirmed" section for leaders."""

import json
from datetime import datetime, timezone

import pytest

from pmo_agents import weekly_status
from pmo_agents.meeting_agent.tools import set_meeting_analysis_enabled, stage_meeting
from pmo_agents.portfolio_intelligence import item_actions
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.state_change_proposals import create_state_change_proposal
from tests.fixtures.portfolio_fixtures import seed_project

QUOTE = "Vendor said on the call they slip delivery two weeks"


def _user(conn, org_id, email, role):
    uid = str(conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)).fetchone()["id"])
    conn.execute("INSERT INTO user_orgs (user_id, org_id, work_role) VALUES (%s, %s, %s)", (uid, org_id, role))
    return uid


@pytest.fixture()
def team(pg_conn, org_id):
    project = seed_project(pg_conn, org_id, "Atlas")
    pm, leader, dev = (_user(pg_conn, org_id, "pm@acme.com", "project_manager"), _user(pg_conn, org_id, "lead@acme.com", "leader"),
                       _user(pg_conn, org_id, "dev@acme.com", "project_manager"))
    for who, role in ((pm, "manager"), (dev, "member")):
        pg_conn.execute("INSERT INTO project_members (project_id, user_id, role) VALUES (%s, %s, %s)", (project, who, role))
    set_meeting_analysis_enabled(pg_conn, org_id, True)
    return {"project": project, "pm": pm, "leader": leader}


def _risk(conn, org_id, team, description, excerpt, key):
    mid = stage_meeting(conn, org_id, "zoom", "Atlas weekly", f"Dana: {excerpt}.", external_id=key,
                        occurred_at=datetime(2026, 10, 12, tzinfo=timezone.utc),
                        attendees=[{"name": "d", "email": "dev@acme.com"}], owner_user_id=team["pm"])
    conn.execute("UPDATE meeting_records SET project_id = %s WHERE id = %s", (team["project"], mid))
    return create_state_change_proposal(
        conn, org_id=org_id, project_id=team["project"], target_type="risk", field_name="create",
        proposed_value={"description": description, "severity": "high"}, rationale="Said in the weekly",
        evidence_refs=[{"meeting_id": mid, "excerpt": excerpt}])


def _accept(conn, proposal):
    conn.execute("UPDATE state_change_proposals SET status = 'accepted', reviewed_at = now() WHERE id = %s", (proposal,))


def test_the_draft_has_confirmed_items_only_and_never_a_quote(pg_conn, org_id, team):
    confirmed = _risk(pg_conn, org_id, team, QUOTE, QUOTE, "a")
    _risk(pg_conn, org_id, team, "Testers are short next sprint", "we lack testers", "b")   # not confirmed
    _accept(pg_conn, confirmed)
    draft = weekly_status.pm_draft(pg_conn, org_id, team["pm"])
    [card] = draft["projects"]
    assert [c["kind"] for c in card["changes"]] == ["risk"] and draft["counts"]["risks"] == 1
    assert QUOTE.lower() not in json.dumps(draft, default=str).lower()
    assert "Testers" not in weekly_status.as_text(draft, title="Status update")


def test_a_disputed_item_stops_counting(pg_conn, org_id, team):
    proposal = _risk(pg_conn, org_id, team, "Vendor delivery may slip", QUOTE, "c")
    _accept(pg_conn, proposal)
    item_actions.record(pg_conn, org_id, "proposal", proposal, team["leader"], "dispute", "Vendor confirmed the date")
    assert weekly_status.pm_draft(pg_conn, org_id, team["pm"])["counts"]["confirmed"] == 0
    item_actions.record(pg_conn, org_id, "proposal", proposal, team["pm"], "resolve_dispute")
    assert weekly_status.pm_draft(pg_conn, org_id, team["pm"])["counts"]["confirmed"] == 1


def test_a_pm_sees_only_the_projects_they_run(pg_conn, org_id, team):
    seed_project(pg_conn, org_id, "Beacon")
    assert [c["project_name"] for c in weekly_status.pm_draft(pg_conn, org_id, team["pm"])["projects"]] == ["Atlas"]


def test_the_leader_summary_keeps_unconfirmed_apart(pg_conn, org_id, team):
    _accept(pg_conn, _risk(pg_conn, org_id, team, "Vendor delivery may slip", QUOTE, "d"))
    _risk(pg_conn, org_id, team, "Testers are short next sprint", "we lack testers in sprint nine", "e")
    view = AttentionView(pg_conn, org_id, team["leader"])
    summary = weekly_status.leader_summary(pg_conn, org_id, view, None)
    assert summary["counts"]["confirmed"] == 1 and summary["counts"]["unconfirmed"] == 1
    text = weekly_status.as_text(summary, title="Portfolio summary")
    assert "NOT YET CONFIRMED" in text and "we lack testers" not in text.lower()


def test_sensitive_meeting_excerpt_cannot_be_laundered_into_a_confirmed_report(pg_conn, org_id, team):
    # The AI paraphrase looks innocuous, but its only support is a private health detail.
    proposal = _risk(pg_conn, org_id, team, "Atlas capacity will be constrained next week",
                     "Dana is having surgery next week", "sensitive-risk")
    _accept(pg_conn, proposal)
    pm = weekly_status.pm_draft(pg_conn, org_id, team["pm"])
    leader = weekly_status.leader_summary(pg_conn, org_id, AttentionView(pg_conn, org_id, team["leader"]), None)
    for report in (pm, leader):
        rendered = weekly_status.as_text(report, title="Weekly update")
        assert "Atlas capacity will be constrained" not in rendered
        assert "surgery" not in rendered
        assert "A new high risk" in rendered


def test_generic_field_changes_do_not_bypass_quote_or_sensitive_content_screening():
    base = {"target_type": "project", "field_name": "status", "task_title": None,
            "project_name": "Atlas", "evidence_refs": [{"excerpt": QUOTE}]}
    copied = weekly_status._change({**base, "proposed_value": QUOTE})
    assert copied["text"] == "A confirmed project change"

    sensitive = weekly_status._change({**base, "proposed_value": "Jordan's salary changes tomorrow",
                                        "evidence_refs": []})
    assert sensitive["text"] == "A confirmed project change"

    ordinary = weekly_status._change({**base, "proposed_value": "at risk", "evidence_refs": []})
    assert ordinary["text"] == "Atlas: status set to at risk"


def test_weekly_summary_screens_the_shared_sensitive_corpus():
    from pathlib import Path
    examples = json.loads((Path(__file__).parent / "data" / "sensitive_examples.json").read_text())
    for category, phrase in examples["sensitive"]:
        assert weekly_status._say("Project staffing may change", [{"excerpt": phrase}], "Hidden") == "Hidden", category
        assert weekly_status._say(phrase, [], "Hidden") == "Hidden", category
    for phrase in examples["project"]:
        assert weekly_status._say(phrase, [], "Hidden") == phrase


def test_copyable_report_blocks_short_verbatim_excerpt_but_allows_a_paraphrase():
    # This four-word quote was below the old six-word repetition threshold.
    quote = "Vendor missed Atlas deadline"
    base = {"target_type": "project", "field_name": "status", "task_title": None,
            "project_name": "Atlas", "evidence_refs": [{"excerpt": quote}],
            "proposed_value": quote}
    assert weekly_status._change(base)["text"] == "A confirmed project change"
    assert weekly_status._say(quote, [{"excerpt": quote}], "Hidden") == "Hidden"
    assert weekly_status._say("Atlas risk increased after vendor delay", [{"excerpt": quote}], "Hidden") != "Hidden"
