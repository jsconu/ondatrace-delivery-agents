"""Set up a meeting: Ondatrace fills in who and why, and the person sends it from their own calendar."""
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest

from pmo_agents import calendar_invite, outside_wording
from pmo_agents.mcp_server import what_needs_attention
from pmo_agents.project_members import set_project_member
from tests.test_mcp_server import _linked_risk


def _query(link):
    return {k: v[0] for k, v in parse_qs(urlsplit(link).query).items()}


def test_outlook_link_fills_in_subject_body_and_people_for_a_work_account():
    link = calendar_invite.url("outlook", "pm@acme.com", "Date check", "Why we meet", ["a@x.com", "b@x.com"])
    assert urlsplit(link).hostname == "outlook.office.com"
    assert _query(link) == {"rru": "addevent", "subject": "Date check", "body": "Why we meet", "to": "a@x.com,b@x.com"}


def test_a_personal_microsoft_account_opens_outlook_live():
    assert urlsplit(calendar_invite.url("outlook", "pm@hotmail.com", "t", "p", [])).hostname == "outlook.live.com"


def test_google_link_opens_the_connected_account():
    link = calendar_invite.url("google", "pm@acme.com", "Date check", "Why", ["a@x.com"])
    assert urlsplit(link).hostname == "calendar.google.com"
    assert _query(link) == {"action": "TEMPLATE", "text": "Date check", "details": "Why", "add": "a@x.com", "authuser": "pm@acme.com"}


def test_plan_prefills_the_project_team_and_offers_the_rest_of_the_org(pg_conn, org_id, member_id):
    source, _ = _linked_risk(pg_conn, org_id)
    item = what_needs_attention(pg_conn, org_id, member_id)["items"][0]
    teammate = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('teammate@example.com', 'x') RETURNING id").fetchone()["id"])
    other = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('other@example.com', 'x') RETURNING id").fetchone()["id"])
    for user in (teammate, other):
        pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (user, org_id))
    set_project_member(pg_conn, org_id, source, teammate, "manager")
    from pmo_agents.portfolio_intelligence.attention_view import AttentionView
    detail = AttentionView.for_member(pg_conn, org_id, member_id).item("finding", item["item_id"])

    plan = calendar_invite.plan(pg_conn, org_id, member_id, item["item_id"], detail)

    assert plan["invitees"] == ["teammate@example.com"]
    assert {"email": "other@example.com", "name": None, "source": "Your organization", "suggested": False} in plan["people"]
    assert plan["title"] == "Discuss: API Program may affect Customer Launch"
    assert [c["provider"] for c in plan["calendars"]] == ["outlook", "google"]


JARGON = ("ondatrace", "scan", "finding", "source-backed", "follow-through", "evidence", "recheck", "impact")


def test_a_decision_check_invite_says_what_to_discuss_without_product_language(pg_conn, org_id):
    project = str(pg_conn.execute("INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'Portal', 'finalized') RETURNING id", (org_id,)).fetchone()["id"])
    decision = str(pg_conn.execute("INSERT INTO decision_records (org_id, project_id, decision_text, actor) "
                                   "VALUES (%s, %s, 'Move the Portal launch to November 21.', 'Morgan') RETURNING id", (org_id, project)).fetchone()["id"])
    detail = {"kind": "outcome_follow_up", "projects": [{"id": project, "name": "Portal"}], "currently_supported": False,
              "headline": "Check decision follow-through: the Portal date in proposal",
              "why": "Needs recheck: the latest scan no longer supports this impact. Previously: This source-backed project date matches.",
              "action": "Review whether this impact still applies.",
              "diffusion": {"decision_id": decision, "label": "Portal", "expected_value": "2026-11-21"}}
    title, body = outside_wording.meeting(pg_conn, org_id, detail)
    assert title == "Confirm the date for Portal"
    assert body == ("Hi, could you help me confirm the target date for Portal?\n\n"
                    "We currently have Nov 21, 2026 as the agreed completion date.\n\n"
                    "What we last agreed: Move the Portal launch to November 21.\n\n"
                    "It would help to confirm whether that date still looks realistic and talk through any changes we may need.")
    assert not any(word in (title + body).lower() for word in JARGON)


@pytest.mark.parametrize("headline,why,action", [
    ("Check decision follow-through: the Portal date in proposal", "This source-backed date matches.", "Review whether this impact still applies."),
    ("Ondatrace saw a signal for Portal", "The scan found evidence.", "Open the finding."),
])
def test_any_invite_drops_product_language(pg_conn, org_id, headline, why, action):
    detail = {"kind": "portfolio_insight", "projects": [{"id": str(uuid4()), "name": "Portal"}], "headline": headline, "why": why, "action": action}
    title, body = outside_wording.meeting(pg_conn, org_id, detail)
    assert not any(word in (title + body).lower() for word in JARGON)
    assert "Portal" in title + body


def test_link_refuses_a_finding_the_person_cannot_see_and_bad_addresses(pg_conn, org_id, member_id):
    with pytest.raises(PermissionError):
        calendar_invite.link(pg_conn, org_id, member_id, str(uuid4()), "outlook", "t", "p", "a@x.com")
    _linked_risk(pg_conn, org_id)
    item = what_needs_attention(pg_conn, org_id, member_id)["items"][0]
    with pytest.raises(ValueError):
        calendar_invite.link(pg_conn, org_id, member_id, item["item_id"], "outlook", "t", "p", "not-an-address")
    with pytest.raises(ValueError):
        calendar_invite.link(pg_conn, org_id, member_id, item["item_id"], "evil", "t", "p", "a@x.com")
    result = calendar_invite.link(pg_conn, org_id, member_id, item["item_id"], "google", "t", "p", "a@x.com, a@x.com")
    assert result["invitees"] == ["a@x.com"] and urlsplit(result["url"]).hostname == "calendar.google.com"


def test_a_follow_up_message_is_plain_too(pg_conn, org_id):
    project = str(pg_conn.execute("INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'Portal', 'finalized') RETURNING id", (org_id,)).fetchone()["id"])
    decision = str(pg_conn.execute("INSERT INTO decision_records (org_id, project_id, decision_text) VALUES (%s, %s, 'Move the launch.') RETURNING id", (org_id, project)).fetchone()["id"])
    detail = {"kind": "outcome_follow_up", "projects": [{"id": project, "name": "Portal"}], "currently_supported": False,
              "headline": "Check decision follow-through: the Portal date", "why": "Needs recheck: the latest scan.",
              "diffusion": {"decision_id": decision, "label": "Portal", "expected_value": "2026-11-21"}}
    draft = outside_wording.message(pg_conn, org_id, detail)
    assert draft["subject"] == "Quick date check: Portal"
    assert "Is that still looking realistic?" in draft["body"]
    assert draft["body"].endswith("Thanks!")
    assert "We agreed: Move the launch" not in draft["body"]
    assert not any(word in (draft["subject"] + draft["body"]).lower() for word in JARGON)


def test_asking_for_a_date_says_so_even_without_a_recorded_decision(pg_conn, org_id):
    detail = {"kind": "contradiction", "projects": [{"id": str(uuid4()), "name": "Portal"}], "headline": "Portal has two target dates: May 1 and May 15"}
    draft = outside_wording.message(pg_conn, org_id, detail, asking_for_date=True)
    assert draft["subject"] == "Quick date check: Portal has two target dates: May 1 and May 15"
    assert "Does that timing still look right to you?" in draft["body"]
    assert draft["body"].endswith("Thanks!")


def test_generic_approval_label_is_not_pasted_into_customer_message(pg_conn, org_id):
    project = str(pg_conn.execute(
        "INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'Timeline Tracking Initiatives', 'finalized') RETURNING id",
        (org_id,)).fetchone()["id"])
    decision = str(pg_conn.execute(
        "INSERT INTO decision_records (org_id, project_id, decision_text) VALUES "
        "(%s, %s, 'Approved project target completion date change.') RETURNING id",
        (org_id, project)).fetchone()["id"])
    detail = {"headline": "Check decision follow-through", "projects": [{"id": project, "name": "Timeline Tracking Initiatives"}],
              "diffusion": {"decision_id": decision, "expected_value": "2027-01-15"}}
    draft = outside_wording.message(pg_conn, org_id, detail)
    assert draft["subject"] == "Quick date check: Timeline Tracking Initiatives"
    assert "Hi, could you help me confirm" in draft["body"]
    assert "Jan 15, 2027" in draft["body"]
    assert "Approved project target completion date change" not in draft["body"]
    assert draft["body"].endswith("Thanks!")


def test_general_suggested_message_is_friendly_without_internal_product_jargon(pg_conn, org_id):
    detail = {"headline": "Project Atlas needs a revised delivery plan",
              "projects": [{"name": "Atlas"}],
              "why": "The vendor moved the delivery window.",
              "action": "Ask the delivery owner for an updated estimate."}
    draft = outside_wording.message(pg_conn, org_id, detail)
    assert draft["subject"].startswith("Quick question:")
    assert draft["body"].startswith("Hi, could we take a quick look")
    assert "For context: The vendor moved" in draft["body"]
    assert "A possible next step: Ask the delivery owner" in draft["body"]
    assert draft["body"].endswith("Thanks!")
    assert not any(word in draft["body"].lower() for word in JARGON)
