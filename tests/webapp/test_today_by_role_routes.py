"""Today follows who is looking: a leader's leads with portfolio issues, a project manager's shows
only their projects' items and their next 14 days."""

import json
from datetime import date, timedelta

from pmo_agents.project_members import set_project_member
from pmo_agents.schedule.tools import create_task
from tests.fixtures.portfolio_fixtures import seed_project


def _finding(conn, org_id, kind, headline, project_ids, decision_needed=False):
    return str(conn.execute(
        "INSERT INTO portfolio_findings (org_id, finding_type, headline, explanation, affected_project_ids, decision_needed) "
        "VALUES (%s, %s, %s, 'Why it matters.', %s::jsonb, %s) RETURNING id",
        (org_id, kind, headline, json.dumps(project_ids), decision_needed),
    ).fetchone()["id"])


def _portfolio(conn, org_id):
    portal = seed_project(conn, org_id, "Portal")
    billing = seed_project(conn, org_id, "Billing")
    _finding(conn, org_id, "cross_project_impact", "Portal slip delays Billing", [portal, billing])
    _finding(conn, org_id, "contradiction", "Portal launch date disagrees", [portal])
    billing_only = _finding(conn, org_id, "contradiction", "Billing budget disagrees", [billing])
    return portal, billing, billing_only


def test_a_leader_sees_portfolio_issues_first_then_each_project(client, pg_conn, org_id):
    _portfolio(pg_conn, org_id)
    text = client.get(f"/orgs/{org_id}/today").text
    assert "Across the portfolio" in text and "Inside one project" in text
    lead = text[text.index("Across the portfolio"):text.index("Inside one project")]
    assert "Portal slip delays Billing" in lead and "Portal launch date disagrees" not in lead
    grouped = text[text.index("Inside one project"):]
    assert "Portal launch date disagrees" in grouped and "Billing budget disagrees" in grouped


def test_a_project_manager_sees_only_their_projects(member_client, pg_conn, org_id, member_user):
    portal, billing, billing_only = _portfolio(pg_conn, org_id)
    pg_conn.execute("UPDATE user_orgs SET can_access_portfolio = false WHERE user_id = %s", (member_user["id"],))
    set_project_member(pg_conn, org_id, portal, member_user["id"], "manager")

    text = member_client.get(f"/orgs/{org_id}/today").text
    assert "Portal launch date disagrees" in text and "Portal slip delays Billing" in text
    assert "Billing budget disagrees" not in text
    assert "Your next 14 days" in text
    assert 'action="/orgs/' + org_id + '/today/focus"' not in text     # no choice without Portfolio access

    # And can't open another project's item by its link, or act on it.
    assert member_client.get(f"/orgs/{org_id}/today/items/finding/{billing_only}").status_code == 404
    for action, data in (("status", {"status": "dismissed"}), ("choose", {"proposal_id": billing_only})):
        resp = member_client.post(
            f"/orgs/{org_id}/attention/findings/{billing_only}/{action}", data=data, follow_redirects=False,
        )
        assert resp.status_code == 303 and "available" in resp.headers["location"]
    assert pg_conn.execute("SELECT status FROM portfolio_findings WHERE id = %s", (billing_only,)).fetchone()["status"] == "open"


def test_a_project_manager_cannot_review_another_projects_proposal_or_decision(member_client, pg_conn, org_id, member_user):
    portal, billing, _ = _portfolio(pg_conn, org_id)
    pg_conn.execute("UPDATE user_orgs SET can_access_portfolio = false WHERE user_id = %s", (member_user["id"],))
    set_project_member(pg_conn, org_id, portal, member_user["id"], "manager")
    proposal = pg_conn.execute(
        "INSERT INTO state_change_proposals (org_id, project_id, target_type, field_name, proposed_value, rationale) "
        "VALUES (%s, %s, 'risk', 'create', '{}'::jsonb, 'x') RETURNING id", (org_id, billing),
    ).fetchone()["id"]
    decision = pg_conn.execute(
        "INSERT INTO decision_records (org_id, project_id, decision_text, status) VALUES (%s, %s, 'Delay cutover', 'proposed') RETURNING id",
        (org_id, billing),
    ).fetchone()["id"]
    for resp in (
        member_client.post(
            f"/orgs/{org_id}/attention/proposals/{proposal}/review", data={"status": "rejected"}, follow_redirects=False,
        ),
        member_client.post(
            f"/orgs/{org_id}/attention/decisions/{decision}/outcome", data={"outcome_status": "met", "summary": "x"},
            follow_redirects=False,
        ),
    ):
        assert resp.status_code == 303 and "available" in resp.headers["location"]
    assert pg_conn.execute("SELECT status FROM state_change_proposals WHERE id = %s", (proposal,)).fetchone()["status"] == "open"
    assert pg_conn.execute("SELECT outcome_status FROM decision_records WHERE id = %s", (decision,)).fetchone()["outcome_status"] == "not_tracked"


def test_the_menu_count_follows_the_same_scope(member_client, pg_conn, org_id, member_user):
    portal, *_ = _portfolio(pg_conn, org_id)
    pg_conn.execute("UPDATE user_orgs SET can_access_portfolio = false WHERE user_id = %s", (member_user["id"],))
    set_project_member(pg_conn, org_id, portal, member_user["id"], "manager")
    text = member_client.get(f"/orgs/{org_id}/today").text
    assert "2 things need you." in text


def test_someone_with_portfolio_access_and_projects_can_switch(member_client, pg_conn, org_id, member_user):
    portal, *_ = _portfolio(pg_conn, org_id)
    set_project_member(pg_conn, org_id, portal, member_user["id"], "manager")

    mine = member_client.get(f"/orgs/{org_id}/today").text
    assert "Billing budget disagrees" not in mine and "Your next 14 days" in mine
    resp = member_client.post(f"/orgs/{org_id}/today/focus", data={"focus": "portfolio"}, follow_redirects=False)
    assert resp.status_code == 303
    everything = member_client.get(f"/orgs/{org_id}/today").text
    assert "Billing budget disagrees" in everything and "Across the portfolio" in everything
    assert member_client.post(f"/orgs/{org_id}/today/focus", data={"focus": "nonsense"}).status_code == 400


def test_no_assignments_never_grant_portfolio_access(member_client, pg_conn, org_id, member_user):
    _, _, hidden = _portfolio(pg_conn, org_id)
    pg_conn.execute("UPDATE user_orgs SET can_access_portfolio = false WHERE user_id = %s", (member_user["id"],))
    text = member_client.get(f"/orgs/{org_id}/today").text
    assert "Billing budget disagrees" not in text and "Portal launch date disagrees" not in text
    assert "You haven't been assigned a project yet" in text
    assert member_client.get(f"/orgs/{org_id}/today/items/finding/{hidden}").status_code == 404
    response = member_client.post(f"/orgs/{org_id}/attention/findings/{hidden}/status",
                                  data={"status": "resolved"}, follow_redirects=False)
    assert response.status_code in (303, 404)
    assert pg_conn.execute("SELECT status FROM portfolio_findings WHERE id = %s", (hidden,)).fetchone()["status"] == "open"
    pg_conn.execute("UPDATE portfolio_findings SET status = 'resolved' WHERE id = %s", (hidden,))
    history = member_client.get(f"/orgs/{org_id}/today/history").text
    assert "Billing budget disagrees" not in history and "0 suggestions found" in history


def test_the_next_14_days_lists_overdue_due_soon_and_slipped(member_client, pg_conn, org_id, member_user):
    portal = seed_project(pg_conn, org_id, "Portal")
    set_project_member(pg_conn, org_id, portal, member_user["id"], "manager")
    today = date.today()
    create_task(pg_conn, portal, "Sign-off", due_date=today - timedelta(days=2))
    create_task(pg_conn, portal, "Load test", due_date=today + timedelta(days=5))
    create_task(pg_conn, portal, "Far away", due_date=today + timedelta(days=40))
    create_task(pg_conn, portal, "Finished", due_date=today + timedelta(days=1), status="done")
    moved = create_task(pg_conn, portal, "Cutover", due_date=today + timedelta(days=30))
    pg_conn.execute(
        "INSERT INTO task_update_log (project_id, task_id, field, previous_value, new_value, rationale, status) "
        "VALUES (%s, %s, 'due_date', %s, %s, 'Vendor late.', 'auto_applied')",
        (portal, moved, str(today + timedelta(days=10)), str(today + timedelta(days=30))),
    )

    text = member_client.get(f"/orgs/{org_id}/today").text
    section = text[text.index("Your next 14 days"):]
    assert "Overdue" in section and "Sign-off" in section
    assert "Due soon" in section and "Load test" in section
    assert "Newly slipped" in section and "Cutover" in section and "20 days later" in section
    assert "Far away" not in section and "Finished" not in section
    # Each line opens its own line on the project's schedule, and names its project with a link.
    assert f'/projects/{portal}?detail=all#line-{moved}"' in section
    assert f'<a href="/orgs/{org_id}/projects/{portal}">Portal</a>' in section


def test_owners_put_people_on_a_project(client, pg_conn, org_id, member_user):
    portal = seed_project(pg_conn, org_id, "Portal")
    resp = client.post(
        f"/orgs/{org_id}/projects/{portal}/people", data={"user_id": member_user["id"], "role": "manager"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    page = client.get(f"/orgs/{org_id}/projects/{portal}").text
    assert "member-user@example.com" in page and "Manager" in page

    client.post(f"/orgs/{org_id}/projects/{portal}/people/{member_user['id']}/remove")
    assert pg_conn.execute("SELECT count(*) AS n FROM project_members").fetchone()["n"] == 0


def test_members_cannot_assign_people(member_client, pg_conn, org_id, member_user):
    portal = seed_project(pg_conn, org_id, "Portal")
    resp = member_client.post(f"/orgs/{org_id}/projects/{portal}/people", data={"user_id": member_user["id"]})
    assert resp.status_code == 403
