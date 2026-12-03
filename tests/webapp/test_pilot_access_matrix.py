"""The pilot access matrix (BACKLOG "Design-partner readiness", item 5): two organizations and two
members with different access, checked across every place a finding can surface -- Today, the item
page, actions, history search, the project page, the MCP server, the organization export -- and
again after a source's access is withdrawn.

People: the owner (test_user), who connected their own email; a teammate (member_user) in the same
organization, who must never see anything resting on the owner's email; and a second organization
whose data nobody in the first may reach.
"""

import json
from contextlib import contextmanager

from fastapi import Depends, Request

from pmo_agents import pilot_exit
from pmo_agents.mcp_server import get_attention_item, what_needs_attention
from pmo_agents.portfolio_intelligence import source_rechecks
from tests.fixtures.portfolio_fixtures import seed_project
from webapp.auth import get_current_user, on_user_resolved
from webapp.deps import get_db
from webapp.main import app

PRIVATE = "Board email: the Vega launch moves to Dec 12 because of the audit."
SHARED = "Vega weekly: integration testing on track."
PRIVATE_HEADLINE = "Vega launch moving to Dec 12 after the audit"
SHARED_HEADLINE = "Vega integration testing needs a second tester"
OTHER_ORG_HEADLINE = "Lyra budget overrun in the other organization"


def _member_get(client, member, *args, **kwargs):
    with _as(member):
        return client.get(*args, **kwargs)


def _member_post(client, member, *args, **kwargs):
    with _as(member):
        return client.post(*args, **kwargs)


@contextmanager
def _as(user):
    """Requests through the one test client are made as `user` (the owner and member clients can't be
    used side by side: both set the same app-wide override)."""
    previous = app.dependency_overrides[get_current_user]
    def as_user(request: Request, conn=Depends(get_db)):
        return on_user_resolved(request, conn, user)
    app.dependency_overrides[get_current_user] = as_user
    try:
        yield
    finally:
        app.dependency_overrides[get_current_user] = previous


def _message(conn, org, body, *, owner=None):
    return str(conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, is_personal, owner_user_id) "
        "VALUES (%s, %s, 'Dana', %s, %s, %s) RETURNING id",
        (org, "google_email" if owner else "slack", body, owner is not None, owner),
    ).fetchone()["id"])


def _finding(conn, org, project, headline, message_id):
    return str(conn.execute(
        "INSERT INTO portfolio_findings (org_id, finding_type, severity, headline, explanation, suggested_action, "
        "affected_project_ids, evidence_refs) VALUES (%s, 'portfolio_insight', 'high', %s, 'Why it matters.', "
        "'Confirm with the owner.', %s::jsonb, %s::jsonb) RETURNING id",
        (org, headline, json.dumps([project]), json.dumps([{"audience": "org", "insight_key": headline[:20]},
                                                            {"inbox_message_id": message_id, "source": "x"}])),
    ).fetchone()["id"])


def _setup(pg_conn, org_id, test_user, member_user):
    project = seed_project(pg_conn, org_id, "Vega", status="finalized")
    for uid in (test_user["id"], member_user["id"]):
        pg_conn.execute("INSERT INTO project_members (project_id, user_id, role) VALUES (%s, %s, 'manager') "
                        "ON CONFLICT DO NOTHING", (project, uid))
    private_msg = _message(pg_conn, org_id, PRIVATE, owner=test_user["id"])
    shared_msg = _message(pg_conn, org_id, SHARED)
    private = _finding(pg_conn, org_id, project, PRIVATE_HEADLINE, private_msg)
    shared = _finding(pg_conn, org_id, project, SHARED_HEADLINE, shared_msg)
    other_org = str(pg_conn.execute("INSERT INTO orgs (name, is_pilot, billing_exempt) VALUES ('Other Org', true, true) RETURNING id")
                    .fetchone()["id"])
    other_project = seed_project(pg_conn, other_org, "Lyra", status="finalized")
    other = _finding(pg_conn, other_org, other_project, OTHER_ORG_HEADLINE, _message(pg_conn, other_org, "Lyra finance."))
    return {"project": project, "private": private, "shared": shared, "private_msg": private_msg,
            "other_org": other_org, "other": other}


def test_a_teammate_never_sees_what_rests_on_someone_elses_email(client, pg_conn, org_id, test_user, member_user):
    s = _setup(pg_conn, org_id, test_user, member_user)

    # Today
    assert PRIVATE_HEADLINE in client.get(f"/orgs/{org_id}/today").text
    member_today = _member_get(client, member_user, f"/orgs/{org_id}/today").text
    assert SHARED_HEADLINE in member_today and PRIVATE_HEADLINE not in member_today
    # the item page
    assert PRIVATE_HEADLINE in client.get(f"/orgs/{org_id}/today/items/finding/{s['private']}").text
    page = _member_get(client, member_user, f"/orgs/{org_id}/today/items/finding/{s['private']}", follow_redirects=True).text
    assert PRIVATE_HEADLINE not in page and "Dec 12" not in page
    # acting on it by posting its id directly
    _member_post(client, member_user, f"/orgs/{org_id}/attention/findings/{s['private']}/status", data={"status": "dismissed"})
    assert pg_conn.execute("SELECT status FROM portfolio_findings WHERE id = %s", (s["private"],)).fetchone()["status"] == "open"
    # the project page
    project_page = _member_get(client, member_user, f"/orgs/{org_id}/projects/{s['project']}").text
    assert PRIVATE_HEADLINE not in project_page
    # the MCP server answers as a member
    assert s["private"] not in [i["item_id"] for i in what_needs_attention(pg_conn, org_id, member_user["id"])["items"]]
    assert s["private"] in [i["item_id"] for i in what_needs_attention(pg_conn, org_id, test_user["id"])["items"]]
    assert "error" in get_attention_item(pg_conn, org_id, member_user["id"], "finding", s["private"])

    # history: once handled, it is searchable by the owner only
    client.post(f"/orgs/{org_id}/attention/findings/{s['private']}/status", data={"status": "resolved"})
    assert PRIVATE_HEADLINE in client.get(f"/orgs/{org_id}/today/history?q=audit").text
    member_history = _member_get(client, member_user, f"/orgs/{org_id}/today/history?q=audit").text
    assert PRIVATE_HEADLINE not in member_history and "0 suggestions found" in member_history


def test_nothing_crosses_between_organizations(client, pg_conn, org_id, test_user, member_user):
    s = _setup(pg_conn, org_id, test_user, member_user)
    other = s["other_org"]
    for path in (f"/orgs/{other}/today", f"/orgs/{other}/today/items/finding/{s['other']}",
                 f"/orgs/{other}/today/history", f"/orgs/{other}/projects"):
        response = client.get(path, follow_redirects=False)
        assert response.status_code in (302, 303, 403, 404), path
        assert OTHER_ORG_HEADLINE not in response.text
    # an item id from the other organization, asked for inside this one
    page = client.get(f"/orgs/{org_id}/today/items/finding/{s['other']}", follow_redirects=True).text
    assert OTHER_ORG_HEADLINE not in page
    assert "error" in get_attention_item(pg_conn, org_id, test_user["id"], "finding", s["other"])
    # the organization export holds only this organization's rows
    exported = json.dumps(pilot_exit.export_org(pg_conn, org_id), default=str)
    assert PRIVATE in exported and OTHER_ORG_HEADLINE not in exported and "Lyra finance." not in exported


def test_withdrawing_a_source_hides_its_finding_from_everyone_and_leaves_a_generic_card(
        client, pg_conn, org_id, test_user, member_user):
    s = _setup(pg_conn, org_id, test_user, member_user)
    pg_conn.execute("UPDATE inbox_messages SET access_mode = 'revoked' WHERE id = %s", (s["private_msg"],))
    source_rechecks.refresh(pg_conn, org_id)
    owner_today = client.get(f"/orgs/{org_id}/today").text
    assert PRIVATE_HEADLINE not in owner_today and "Dec 12" not in owner_today
    assert source_rechecks.HEADLINE in owner_today            # the owner, who could read it, is told to recheck
    member_today = _member_get(client, member_user, f"/orgs/{org_id}/today").text
    assert PRIVATE_HEADLINE not in member_today and source_rechecks.HEADLINE not in member_today
    assert "error" in get_attention_item(pg_conn, org_id, test_user["id"], "finding", s["private"])
