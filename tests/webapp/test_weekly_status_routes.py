"""The status draft and portfolio summary pages render, and only a leader gets the portfolio summary."""

import pytest

from pmo_agents.config import settings
from tests.fixtures.portfolio_fixtures import seed_project


@pytest.fixture()
def pilot(monkeypatch, pg_conn, org_id):
    monkeypatch.setattr(settings, "pilot_setup", True)
    pg_conn.execute("UPDATE orgs SET is_pilot = true, pilot_sources = %s, pilot_meeting_tools = %s, "
                    "meeting_analysis_enabled = true, pilot_outcome = %s WHERE id = %s",
                    (["jira"], ["zoom"], '{"outcome": "Ship it"}', org_id))


def test_the_status_draft_renders(client, pg_conn, org_id, test_user):
    project = seed_project(pg_conn, org_id, "Atlas")
    pg_conn.execute("INSERT INTO project_members (project_id, user_id, role) VALUES (%s, %s, 'manager')", (project, test_user["id"]))
    page = client.get(f"/orgs/{org_id}/status-draft")
    assert page.status_code == 200 and "Your projects this week" in page.text and "Atlas" in page.text
    assert "Copy as text" in page.text


def test_only_a_leader_gets_the_portfolio_summary(pilot, client, pg_conn, org_id):
    pg_conn.execute("UPDATE user_orgs SET work_role = 'project_manager' WHERE org_id = %s", (org_id,))
    page = client.get(f"/orgs/{org_id}/portfolio-summary", follow_redirects=False)
    assert page.status_code == 303 and page.headers["location"].endswith("/status-draft")
    pg_conn.execute("UPDATE user_orgs SET work_role = 'leader' WHERE org_id = %s", (org_id,))
    page = client.get(f"/orgs/{org_id}/portfolio-summary")
    assert page.status_code == 200 and "Not yet confirmed" in page.text and "waiting for a PM" in page.text
    assert "Working toward <strong>Ship it</strong>" in page.text



def test_the_owner_sees_everyones_usage(client, pg_conn, org_id, member_user):
    page = client.get(f"/orgs/{org_id}/usage")
    assert page.status_code == 200 and "Pilot usage" in page.text and member_user["email"] in page.text


def test_a_member_sees_only_their_own_usage(member_client, org_id, test_user):
    page = member_client.get(f"/orgs/{org_id}/usage")
    assert page.status_code == 200 and "Your usage" in page.text and test_user["email"] not in page.text.split("<table")[1]
