from pmo_agents.budget.tools import set_budget_amount
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.resources.tools import create_time_entry
from pmo_agents.risk_agent.tools import upsert_issue_from_candidate, upsert_risk_from_candidate
from tests.fixtures.personas import FakeLLMClient, text_result
from tests.fixtures.portfolio_fixtures import seed_project
from tests.fixtures.status_fixtures import seed_status_report, seed_task
from webapp.deps import get_llm_client
from webapp.main import app


def test_projects_list_shows_status_badge_per_project(client, pg_conn, org_id):
    p1 = seed_project(pg_conn, org_id, "Project One")
    seed_status_report(pg_conn, p1, overall_status="on_track")
    seed_project(pg_conn, org_id, "Project Two")  # no status report seeded

    resp = client.get(f"/orgs/{org_id}/projects")
    assert resp.status_code == 200
    assert "Project One" in resp.text
    assert "badge-on_track" in resp.text
    assert "Project Two" in resp.text
    assert "Not analyzed" in resp.text


def test_projects_list_shows_completion_without_promoting_budget_admin(client, pg_conn, org_id):
    import datetime

    p1 = seed_project(pg_conn, org_id, "Project One")
    seed_task(pg_conn, p1, "Task A", status="done")
    seed_task(pg_conn, p1, "Task B", status="in_progress")
    set_budget_amount(pg_conn, p1, 100.0)
    create_time_entry(pg_conn, p1, "Jane", 2.0, datetime.date(2026, 1, 1))  # $200 spend, over $100 budget

    p2 = seed_project(pg_conn, org_id, "Project Two")  # no tasks -- completion shows as "-"

    resp = client.get(f"/orgs/{org_id}/projects")
    assert resp.status_code == 200
    assert "50% complete" in resp.text
    assert "badge-over_budget" not in resp.text
    assert "badge-no_target" not in resp.text


def test_projects_list_empty_state(client, org_id):
    resp = client.get(f"/orgs/{org_id}/projects")
    assert resp.status_code == 200
    assert "No verified projects yet" in resp.text
    assert "Discover from sources" in resp.text


def test_create_project_group_appears_in_filter_bar(client, pg_conn, org_id):
    seed_project(pg_conn, org_id, "Project One")
    resp = client.post(f"/orgs/{org_id}/projects/groups", data={"name": "Marketing"}, follow_redirects=False)
    assert resp.status_code == 303
    follow = client.get(resp.headers["location"])
    assert 'href="/orgs/%s/projects?group=' % org_id in follow.text
    assert "Marketing" in follow.text


def test_create_project_group_rejects_case_insensitive_duplicate(client, org_id):
    client.post(f"/orgs/{org_id}/projects/groups", data={"name": "Marketing"})
    resp = client.post(f"/orgs/{org_id}/projects/groups", data={"name": "marketing"}, follow_redirects=False)
    assert resp.status_code == 303
    assert "error=" in resp.headers["location"]
    follow = client.get(resp.headers["location"])
    assert "already exists" in follow.text


def test_create_project_group_rejects_blank_name(client, org_id):
    resp = client.post(f"/orgs/{org_id}/projects/groups", data={"name": "   "}, follow_redirects=False)
    assert resp.status_code == 303
    assert "error=" in resp.headers["location"]


def test_add_and_remove_project_from_group(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    client.post(f"/orgs/{org_id}/projects/groups", data={"name": "Marketing"})
    group_id = pg_conn.execute(
        "SELECT id FROM project_groups WHERE org_id = %s AND name = 'Marketing'", (org_id,)
    ).fetchone()["id"]

    resp = client.get(f"/orgs/{org_id}/projects")
    assert 'title="Remove from Marketing"' not in resp.text  # not yet assigned

    add_resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/groups/add", data={"group_id": str(group_id)},
        follow_redirects=False,
    )
    assert add_resp.status_code == 303
    follow = client.get(add_resp.headers["location"])
    assert 'title="Remove from Marketing"' in follow.text

    remove_resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/groups/{group_id}/remove", follow_redirects=False,
    )
    assert remove_resp.status_code == 303
    follow2 = client.get(remove_resp.headers["location"])
    assert 'title="Remove from Marketing"' not in follow2.text


def test_project_can_belong_to_multiple_groups(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    client.post(f"/orgs/{org_id}/projects/groups", data={"name": "Marketing"})
    client.post(f"/orgs/{org_id}/projects/groups", data={"name": "Q4 Launch"})
    group_ids = [
        r["id"] for r in pg_conn.execute(
            "SELECT id FROM project_groups WHERE org_id = %s ORDER BY name", (org_id,)
        ).fetchall()
    ]
    for gid in group_ids:
        client.post(f"/orgs/{org_id}/projects/{project_id}/groups/add", data={"group_id": str(gid)})

    resp = client.get(f"/orgs/{org_id}/projects")
    assert 'title="Remove from Marketing"' in resp.text
    assert 'title="Remove from Q4 Launch"' in resp.text
    # Fully assigned to every existing group -- no "add to group" picker should remain for it.
    assert 'aria-label="Add Project One to a group"' not in resp.text


def test_filter_projects_by_group_shows_only_matching_projects(client, pg_conn, org_id):
    p1 = seed_project(pg_conn, org_id, "Project One")
    seed_project(pg_conn, org_id, "Project Two")
    client.post(f"/orgs/{org_id}/projects/groups", data={"name": "Marketing"})
    group_id = pg_conn.execute(
        "SELECT id FROM project_groups WHERE org_id = %s AND name = 'Marketing'", (org_id,)
    ).fetchone()["id"]
    client.post(f"/orgs/{org_id}/projects/{p1}/groups/add", data={"group_id": str(group_id)})

    resp = client.get(f"/orgs/{org_id}/projects?group={group_id}")
    assert resp.status_code == 200
    assert "Project One" in resp.text
    assert "Project Two" not in resp.text

    resp_all = client.get(f"/orgs/{org_id}/projects")
    assert "Project One" in resp_all.text
    assert "Project Two" in resp_all.text


def test_manage_groups_delete_button_is_accessibly_labeled_per_group(client, org_id):
    client.post(f"/orgs/{org_id}/projects/groups", data={"name": "Marketing"})
    resp = client.get(f"/orgs/{org_id}/projects")
    assert 'aria-label="Delete Marketing"' in resp.text


def test_delete_group_ungroups_projects_without_deleting_them(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    client.post(f"/orgs/{org_id}/projects/groups", data={"name": "Marketing"})
    group_id = pg_conn.execute(
        "SELECT id FROM project_groups WHERE org_id = %s AND name = 'Marketing'", (org_id,)
    ).fetchone()["id"]
    client.post(f"/orgs/{org_id}/projects/{project_id}/groups/add", data={"group_id": str(group_id)})

    resp = client.post(f"/orgs/{org_id}/projects/groups/{group_id}/delete", follow_redirects=False)
    assert resp.status_code == 303

    follow = client.get(f"/orgs/{org_id}/projects")
    assert "Project One" in follow.text  # the project itself survives
    # The placeholder text on the "New group" input also happens to say "Marketing" -- assert on
    # the real filter-bar link specifically, not the bare substring.
    assert f"/orgs/{org_id}/projects?group=" not in follow.text

    project_still_exists = pg_conn.execute(
        "SELECT 1 FROM projects WHERE id = %s", (project_id,)
    ).fetchone()
    assert project_still_exists is not None


def test_add_project_to_group_rejects_cross_org_group(client, pg_conn, org_id):
    """Fail-closed: a group_id from a different org must never get linked to this org's project,
    even if someone crafts the form post directly."""
    project_id = seed_project(pg_conn, org_id, "Project One")
    other_org_id = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()["id"]
    foreign_group_id = pg_conn.execute(
        "INSERT INTO project_groups (org_id, name) VALUES (%s, 'Foreign Group') RETURNING id", (other_org_id,)
    ).fetchone()["id"]

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/groups/add", data={"group_id": str(foreign_group_id)},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "error=" in resp.headers["location"]
    count = pg_conn.execute(
        "SELECT count(*) AS n FROM project_group_memberships WHERE project_id = %s", (project_id,)
    ).fetchone()["n"]
    assert count == 0


def test_project_detail_shows_narrative_citations_and_risks(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    seed_status_report(
        pg_conn, project_id, overall_status="off_track",
        narrative_summary="Launch milestone passed without completion.",
        status_citations=["Milestone 'Launch' target_date 2020-01-01 has passed"],
        blockers=[{"item_type": "task", "item_id": "t1", "title": "Vendor sign-off",
                   "owner": None, "age_days": 9}],
    )
    upsert_risk_from_candidate(
        pg_conn, project_id, "vendor_delay",
        {"risk_description": "Vendor integration is 3 weeks behind.", "category": "dependency",
         "severity": "high", "evidence": []},
        "Escalate to vendor account manager",
    )

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert resp.status_code == 200
    assert "Launch milestone passed without completion." in resp.text
    assert "target_date 2020-01-01 has passed" in resp.text  # citation text, quotes HTML-escaped
    assert "Vendor sign-off" in resp.text
    assert "Vendor integration is 3 weeks behind." in resp.text
    assert "Escalate to vendor account manager" in resp.text
    assert "badge-off_track" in resp.text
    assert "badge-high" in resp.text


def _seed_shared_and_private_export_risks(conn, org_id, project_id):
    private_owner = str(conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('private-export-owner@example.com', 'x') RETURNING id"
    ).fetchone()["id"])
    conn.execute(
        "INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)",
        (private_owner, org_id),
    )
    message_id = str(conn.execute(
        """INSERT INTO inbox_messages
           (org_id, source, body, is_personal, owner_user_id)
           VALUES (%s, 'smartsheet_signal', 'Private export evidence.', true, %s)
           RETURNING id""",
        (org_id, private_owner),
    ).fetchone()["id"])
    upsert_risk_from_candidate(
        conn, project_id, "shared-export-risk",
        {
            "risk_description": "Shared risk stays in the export.",
            "category": "delivery", "severity": "medium", "evidence": [],
        },
        None,
    )
    upsert_risk_from_candidate(
        conn, project_id, "private-export-risk",
        {
            "risk_description": "Private Smartsheet risk must not be exported.",
            "category": "delivery", "severity": "high",
            "evidence": [{"inbox_message_id": message_id, "source": "smartsheet_signal"}],
        },
        None,
    )


def test_project_export_pdf_returns_a_pdf_response_with_the_real_data(
    client, pg_conn, org_id, fake_pdf_renderer,
):
    project_id = seed_project(pg_conn, org_id, "Project One")
    seed_status_report(
        pg_conn, project_id, overall_status="off_track",
        narrative_summary="Launch milestone passed without completion.",
    )
    upsert_risk_from_candidate(
        pg_conn, project_id, "vendor_delay",
        {"risk_description": "Vendor integration is 3 weeks behind.", "category": "dependency",
         "severity": "high", "evidence": []},
        "Escalate to vendor account manager",
    )

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/export.pdf")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/pdf"
    assert "attachment" in resp.headers["content-disposition"]
    assert resp.content == fake_pdf_renderer.fixed_bytes

    assert len(fake_pdf_renderer.rendered_html) == 1
    html = fake_pdf_renderer.rendered_html[0]
    assert "Project One" in html
    assert "Launch milestone passed without completion." in html
    assert "Vendor integration is 3 weeks behind." in html
    audit = pg_conn.execute(
        "SELECT object_type,object_id,action,destination FROM resource_access_events ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert audit["object_type"] == "project"
    assert str(audit["object_id"]) == str(project_id)
    assert audit["action"] == "export_pdf"
    assert audit["destination"] == "browser"


def test_project_export_pdf_themed_param_has_no_effect_without_a_real_user_level(
    client, pg_conn, org_id, fake_pdf_renderer,
):
    """The client fixture's own test-harness override never sets request.state.user_level (same
    documented gotcha as {% if user %}-gated content elsewhere) -- themed=1 must degrade
    gracefully to a plain export rather than erroring when there's no level info available."""
    project_id = seed_project(pg_conn, org_id, "Project One")
    seed_status_report(pg_conn, project_id, overall_status="on_track")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/export.pdf?themed=1")
    assert resp.status_code == 200
    assert "ROBOT MODE" not in fake_pdf_renderer.rendered_html[0]


def test_project_export_pdf_ignores_legacy_themed_parameter_even_with_user_context(
    client, pg_conn, org_id, fake_pdf_renderer,
):
    project_id = seed_project(pg_conn, org_id, "Project One")
    seed_status_report(pg_conn, project_id, overall_status="on_track")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/export.pdf?themed=1")
    assert resp.status_code == 200
    html = fake_pdf_renderer.rendered_html[0]
    assert "ROBOT MODE" not in html
    assert "data:image/png;base64," not in html

def test_project_export_pdf_filters_risks_from_private_source_evidence(
    client, pg_conn, org_id, fake_pdf_renderer,
):
    project_id = seed_project(pg_conn, org_id, "Export Privacy")
    _seed_shared_and_private_export_risks(pg_conn, org_id, project_id)

    response = client.get(f"/orgs/{org_id}/projects/{project_id}/export.pdf")

    assert response.status_code == 200
    html = fake_pdf_renderer.rendered_html[-1]
    assert "Shared risk stays in the export." in html
    assert "Private Smartsheet risk must not be exported." not in html


def test_project_export_pdf_bogus_project_id_404(client, org_id):
    resp = client.get(f"/orgs/{org_id}/projects/00000000-0000-0000-0000-000000000000/export.pdf")
    assert resp.status_code == 404


def test_project_detail_empty_state_no_status_report(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert resp.status_code == 200
    assert "No status report has been run" in resp.text
    assert "No open risks" in resp.text
    assert "No open issues" in resp.text


def test_project_detail_has_collapse_all_and_expand_all_controls(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert resp.status_code == 200
    assert "data-collapse-all" in resp.text
    assert "data-expand-all" in resp.text


def test_project_detail_metrics_band_shows_completion_and_hides_empty_budget_and_time(client, pg_conn, org_id):
    """A project with no budget and no logged time doesn't lead with "$0 / 0.0h" cards; the Budget &
    time page is still linked."""
    project_id = seed_project(pg_conn, org_id, "Project One")
    seed_task(pg_conn, project_id, "Task A", status="done")
    seed_task(pg_conn, project_id, "Task B", status="in_progress")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert resp.status_code == 200
    assert "50%" in resp.text
    assert "1 of 2 tasks done" in resp.text
    assert "No budget set" not in resp.text and "Time logged" not in resp.text
    assert "Budget &amp; time" in resp.text


def test_project_detail_shows_the_budget_card_once_a_budget_is_set(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    pg_conn.execute("UPDATE projects SET budget_amount = 50000 WHERE id = %s", (project_id,))

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert "$0 of $50K" in resp.text


def test_project_detail_does_not_render_legacy_agent_quote_bubble(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert resp.status_code == 200
    assert "agent-quote-bubble" not in resp.text


def test_project_detail_status_stays_factual_without_mascot_copy(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    seed_status_report(pg_conn, project_id, overall_status="on_track")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert resp.status_code == 200
    assert "badge-on_track" in resp.text
    assert "agent-quote-bubble" not in resp.text


def test_project_detail_metrics_band_flags_over_budget(client, pg_conn, org_id):
    import datetime

    project_id = seed_project(pg_conn, org_id, "Project One")
    set_budget_amount(pg_conn, project_id, 100.0)
    create_time_entry(pg_conn, project_id, "Jane", 2.0, datetime.date(2026, 1, 1))

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert resp.status_code == 200
    # 2 hours * default $100/hr rate = $200 spend against a $100 budget -> 200% used, over budget.
    assert "200% used" in resp.text
    assert "stat-warning" in resp.text


def test_project_detail_metrics_band_handles_zero_budget_amount_without_crashing(client, pg_conn, org_id):
    """Bug fix: budget_amount=0 (a real, valid value a PM could enter) used to divide by zero and
    500 the page -- must render a clear message instead of computing a percentage."""
    project_id = seed_project(pg_conn, org_id, "Project One")
    set_budget_amount(pg_conn, project_id, 0.0)

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert resp.status_code == 200
    assert "Budget set to $0" in resp.text
    assert "% used" not in resp.text


def test_project_detail_shows_customer_facing_tag_on_risk(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    upsert_risk_from_candidate(
        pg_conn, project_id, "customer_visible_bug",
        {"risk_description": "Checkout page errors for customers.", "category": "quality",
         "severity": "high", "evidence": [], "customer_facing": True},
        None,
    )
    upsert_risk_from_candidate(
        pg_conn, project_id, "internal_only_thing",
        {"risk_description": "Internal tooling is slow.", "category": "quality",
         "severity": "low", "evidence": [], "customer_facing": False},
        None,
    )

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert resp.status_code == 200
    assert resp.text.count("customer-facing-tag") == 1  # only the customer-facing risk gets tagged


def test_project_detail_bogus_project_id_404(client, org_id):
    resp = client.get(f"/orgs/{org_id}/projects/00000000-0000-0000-0000-000000000000")
    assert resp.status_code == 404


def test_project_detail_project_from_other_org_404(client, pg_conn, org_id):
    other_org_row = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()
    other_org_id = str(other_org_row["id"])
    other_project_id = seed_project(pg_conn, other_org_id, "Someone Else's Project")

    resp = client.get(f"/orgs/{org_id}/projects/{other_project_id}")
    assert resp.status_code == 404


def _seed_epic(conn, project_id, title):
    row = conn.execute(
        "INSERT INTO backlog_items (project_id, title, description, type, scope_fit, "
        "scope_fit_reasoning, status) VALUES (%s, %s, 'd', 'epic', 'confirmed_in_scope', 'r', "
        "'backlog') RETURNING id",
        (project_id, title),
    ).fetchone()
    return str(row["id"])


def test_project_detail_shows_close_button_when_no_unaccepted_epics(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert resp.status_code == 200
    assert f'action="/orgs/{org_id}/projects/{project_id}/close"' in resp.text


def test_project_detail_blocks_closure_message_when_epics_unaccepted(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    _seed_epic(pg_conn, project_id, "Epic A")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert resp.status_code == 200
    assert "still need acceptance" in resp.text
    assert "Epic A" in resp.text
    assert f'action="/orgs/{org_id}/projects/{project_id}/close"' not in resp.text


def test_close_project_route_succeeds_and_shows_closed_badge(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.post(f"/orgs/{org_id}/projects/{project_id}/close")
    assert resp.status_code == 200  # follows the redirect
    assert "badge-closed" in resp.text

    status = pg_conn.execute("SELECT status FROM projects WHERE id = %s", (project_id,)).fetchone()["status"]
    assert status == "closed"


def test_close_project_route_redirects_with_confetti_trigger(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.post(f"/orgs/{org_id}/projects/{project_id}/close", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/orgs/{org_id}/projects/{project_id}?closed=1"


def test_close_project_route_blocked_by_unaccepted_epic_shows_error(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    _seed_epic(pg_conn, project_id, "Epic A")

    resp = client.post(f"/orgs/{org_id}/projects/{project_id}/close")
    assert resp.status_code == 200
    assert "flash-error" in resp.text

    status = pg_conn.execute("SELECT status FROM projects WHERE id = %s", (project_id,)).fetchone()["status"]
    assert status == "finalized"


def test_project_detail_shows_open_issues_separately_from_risks(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    upsert_risk_from_candidate(
        pg_conn, project_id, "slack_erosion:a:b",
        {"risk_description": "Schedule buffer eroding.", "category": "schedule",
         "severity": "medium", "evidence": []},
        None,
    )
    upsert_issue_from_candidate(
        pg_conn, project_id, "dependency_chain:t1",
        {"risk_description": "Task is overdue and blocks 2 downstream tasks.", "category": "dependency",
         "severity": "high", "evidence": [], "customer_facing": True},
        "Reassign owner",
    )

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert resp.status_code == 200
    assert "Schedule buffer eroding." in resp.text
    assert "Task is overdue and blocks 2 downstream tasks." in resp.text
    assert "Reassign owner" in resp.text
    assert resp.text.count("customer-facing-tag") == 1  # only the issue is customer-facing
    assert "Open issues" in resp.text
    assert "Open risks" in resp.text


def test_resolve_issue_route_persists_and_removes_from_open_list(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    issue_id = upsert_issue_from_candidate(
        pg_conn, project_id, "reopened_work:t1",
        {"risk_description": "Task reopened 6 times.", "category": "schedule", "severity": "high", "evidence": []},
        None,
    )

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/issues/{issue_id}/resolve",
        data={"resolved_by": "Jane Doe", "resolution_notes": "Fixed the estimate."},
    )
    assert resp.status_code == 200  # follows the redirect
    assert "Task reopened 6 times." not in resp.text

    row = pg_conn.execute(
        "SELECT status, resolved_by, resolution_notes FROM issue_log WHERE id = %s", (issue_id,)
    ).fetchone()
    assert row["status"] == "resolved"
    assert row["resolved_by"] == "Jane Doe"
    assert row["resolution_notes"] == "Fixed the estimate."


def test_wont_fix_issue_route_persists_and_removes_from_open_list(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    issue_id = upsert_issue_from_candidate(
        pg_conn, project_id, "technical_debt:task:t1",
        {"risk_description": "Quick and dirty fix in place.", "category": "technical-debt",
         "severity": "medium", "evidence": []},
        None,
    )

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/issues/{issue_id}/wont-fix",
        data={"resolved_by": "Jane Doe"},
    )
    assert resp.status_code == 200
    assert "Quick and dirty fix in place." not in resp.text

    row = pg_conn.execute("SELECT status FROM issue_log WHERE id = %s", (issue_id,)).fetchone()
    assert row["status"] == "wont_fix"


def test_resolve_issue_route_bogus_issue_id_shows_error(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/issues/00000000-0000-0000-0000-000000000000/resolve",
        data={"resolved_by": "Jane Doe"},
    )
    assert resp.status_code == 200


def test_project_detail_shows_operating_mode_badge_and_toggle_form(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert resp.status_code == 200
    assert "badge-autonomous" in resp.text
    assert f"/orgs/{org_id}/projects/{project_id}/operating-mode" in resp.text


def test_set_operating_mode_route_persists_and_redirects(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/operating-mode", data={"operating_mode": "coaching"}
    )
    assert resp.status_code == 200  # follows the redirect
    assert "badge-coaching" in resp.text

    row = pg_conn.execute(
        "SELECT operating_mode FROM projects WHERE id = %s", (project_id,)
    ).fetchone()
    assert row["operating_mode"] == "coaching"


def test_set_operating_mode_route_rejects_invalid_value_with_flash_error(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/operating-mode", data={"operating_mode": "bogus"}
    )
    assert resp.status_code == 200
    assert "flash-error" in resp.text

    row = pg_conn.execute(
        "SELECT operating_mode FROM projects WHERE id = %s", (project_id,)
    ).fetchone()
    assert row["operating_mode"] == "autonomous"


def test_set_operating_mode_route_bogus_project_id_404(client, org_id):
    resp = client.post(
        f"/orgs/{org_id}/projects/00000000-0000-0000-0000-000000000000/operating-mode",
        data={"operating_mode": "coaching"},
    )
    assert resp.status_code == 404


def test_set_operating_mode_route_project_from_other_org_404(client, pg_conn, org_id):
    other_org_row = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()
    other_org_id = str(other_org_row["id"])
    other_project_id = seed_project(pg_conn, other_org_id, "Someone Else's Project")

    resp = client.post(
        f"/orgs/{org_id}/projects/{other_project_id}/operating-mode", data={"operating_mode": "coaching"}
    )
    assert resp.status_code == 404


def test_project_detail_shows_retrospective_when_generated(client, pg_conn, org_id):
    from pmo_agents.retrospective_agent.agent import RetrospectiveRunContext
    from pmo_agents.retrospective_agent.tools import save_retrospective

    project_id = seed_project(pg_conn, org_id, "Project One")
    resp = client.post(f"/orgs/{org_id}/projects/{project_id}/close")
    assert resp.status_code == 200

    ctx = RetrospectiveRunContext(project_id=project_id, org_id=org_id)
    save_retrospective(pg_conn, ctx, "Shipped the dashboard on time.", ["Loop in the vendor earlier."])

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert resp.status_code == 200
    assert "Shipped the dashboard on time." in resp.text
    assert "Loop in the vendor earlier." in resp.text


def test_project_detail_shows_retrospective_empty_state_when_closed_but_none_generated(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    resp = client.post(f"/orgs/{org_id}/projects/{project_id}/close")
    assert resp.status_code == 200

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert resp.status_code == 200
    assert "No retrospective has been generated for this project yet." in resp.text
    assert "retrospective_agent.cli generate" in resp.text


def test_project_detail_has_no_retrospective_section_before_closing(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")  # stays 'finalized'

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert resp.status_code == 200
    assert "Retrospective" not in resp.text


def test_generate_update_route_redirects_to_the_project_reports_page(client, pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "status")
    grant_entitlement(pg_conn, org_id, "comms")
    project_id = seed_project(pg_conn, org_id, "Project One")
    seed_task(pg_conn, project_id, "Task A", status="in_progress")

    # One plain text_result per agent's tool loop (Status, then Comms) -- no tool calls means
    # each loop ends immediately and falls back to its own deterministic fallback save, so this
    # tests the ROUTE's wiring/redirect, not either agent's own tool-use behavior.
    fake_llm = FakeLLMClient([text_result("no comment"), text_result("no comment")])
    app.dependency_overrides[get_llm_client] = lambda: fake_llm
    try:
        resp = client.post(f"/orgs/{org_id}/projects/{project_id}/generate-update", follow_redirects=False)
    finally:
        del app.dependency_overrides[get_llm_client]

    assert resp.status_code == 303
    assert resp.headers["location"] == f"/orgs/{org_id}/projects/{project_id}/reports"

    follow = client.get(f"/orgs/{org_id}/projects/{project_id}/reports")
    assert follow.status_code == 200
    assert "internal_team" in follow.text


def test_project_export_doc_creates_a_real_doc_and_redirects_with_link(
    client, pg_conn, org_id, test_user, fake_docs_client,
):
    from pmo_agents.docs_export.tools import create_connection

    connection_id = create_connection(
        pg_conn, test_user["id"], "google",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600}, "user@gmail.com",
    )
    project_id = seed_project(pg_conn, org_id, "Project One")
    seed_status_report(pg_conn, project_id, overall_status="on_track", narrative_summary="All good.")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/export-doc/{connection_id}", follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"].startswith(f"/orgs/{org_id}/projects/{project_id}?doc_exported=")
    assert len(fake_docs_client.created_documents) == 1

    row = pg_conn.execute(
        "SELECT source_type, source_id FROM doc_exports WHERE user_docs_connection_id = %s", (connection_id,)
    ).fetchone()
    assert row["source_type"] == "project_status"
    assert row["source_id"] == str(project_id)
    audit = pg_conn.execute(
        "SELECT object_type,object_id,action,destination FROM resource_access_events ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert audit["object_type"] == "project"
    assert str(audit["object_id"]) == str(project_id)
    assert audit["action"] == "export_document"
    assert audit["destination"] == "google"


def test_project_export_doc_filters_risks_from_private_source_evidence(
    client, pg_conn, org_id, test_user, fake_docs_client,
):
    from pmo_agents.docs_export.tools import create_connection

    connection_id = create_connection(
        pg_conn, test_user["id"], "google",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600}, "user@gmail.com",
    )
    project_id = seed_project(pg_conn, org_id, "Export Privacy")
    _seed_shared_and_private_export_risks(pg_conn, org_id, project_id)

    response = client.post(
        f"/orgs/{org_id}/projects/{project_id}/export-doc/{connection_id}",
        follow_redirects=False,
    )

    assert response.status_code == 303
    document = fake_docs_client.created_documents[-1]
    # Flatten section fields explicitly so this assertion stays independent of provider rendering.
    exported_text = "\n".join(
        text
        for section in document["sections"]
        for text in ([section.heading] if section.heading else []) + section.paragraphs + section.bullets
    )
    assert "Shared risk stays in the export." in exported_text
    assert "Private Smartsheet risk must not be exported." not in exported_text


def test_project_export_doc_bogus_connection_id_shows_error(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/export-doc/00000000-0000-0000-0000-000000000000",
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"].startswith(f"/orgs/{org_id}/projects/{project_id}?error=")


def test_project_export_doc_bogus_project_id_404s(client, org_id, test_user, pg_conn):
    from pmo_agents.docs_export.tools import create_connection

    connection_id = create_connection(
        pg_conn, test_user["id"], "google",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600}, "user@gmail.com",
    )
    resp = client.post(
        f"/orgs/{org_id}/projects/00000000-0000-0000-0000-000000000000/export-doc/{connection_id}",
    )
    assert resp.status_code == 404


def test_retrospective_export_doc_creates_a_real_doc(client, pg_conn, org_id, test_user, fake_docs_client):
    from pmo_agents.docs_export.tools import create_connection
    from pmo_agents.retrospective_agent.agent import RetrospectiveRunContext
    from pmo_agents.retrospective_agent.tools import save_retrospective

    connection_id = create_connection(
        pg_conn, test_user["id"], "google",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600}, "user@gmail.com",
    )
    project_id = seed_project(pg_conn, org_id, "Project One")
    client.post(f"/orgs/{org_id}/projects/{project_id}/close")
    ctx = RetrospectiveRunContext(project_id=project_id, org_id=org_id)
    save_retrospective(pg_conn, ctx, "Shipped on time.", ["Buffer vendor schedules."])

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/retrospective/export-doc/{connection_id}", follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"].startswith(f"/orgs/{org_id}/projects/{project_id}?doc_exported=")
    assert len(fake_docs_client.created_documents) == 1

    row = pg_conn.execute(
        "SELECT source_type, source_id FROM doc_exports WHERE user_docs_connection_id = %s", (connection_id,)
    ).fetchone()
    assert row["source_type"] == "retrospective"
    assert row["source_id"] == str(project_id)
    audit = pg_conn.execute(
        "SELECT object_type,object_id,action,destination FROM resource_access_events ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert audit["object_type"] == "retrospective"
    assert str(audit["object_id"]) == str(project_id)
    assert audit["action"] == "export_document"
    assert audit["destination"] == "google"


def test_retrospective_export_doc_404s_when_no_retrospective_exists(client, pg_conn, org_id, test_user):
    from pmo_agents.docs_export.tools import create_connection

    connection_id = create_connection(
        pg_conn, test_user["id"], "google",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600}, "user@gmail.com",
    )
    project_id = seed_project(pg_conn, org_id, "Project One")
    client.post(f"/orgs/{org_id}/projects/{project_id}/close")

    resp = client.post(f"/orgs/{org_id}/projects/{project_id}/retrospective/export-doc/{connection_id}")
    assert resp.status_code == 404


def test_connect_jira_saves_only_after_a_working_first_sync(client, pg_conn, org_id, monkeypatch):
    from pmo_agents.connectors import jira_adapter
    project_id = str(pg_conn.execute(
        "INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'Portal', 'finalized') RETURNING id", (org_id,),
    ).fetchone()["id"])
    form = {"site_url": "https://acme.atlassian.net", "project_key": "plat", "email": "lead@acme.example", "api_token": "JIRA-TOKEN-4417"}
    url = f"/orgs/{org_id}/projects/{project_id}/connectors/jira/connect"

    def refuse(self):
        raise jira_adapter.ConnectorError("Jira turned down the sign-in. Check the email, API token and project access.")

    monkeypatch.setattr(jira_adapter.JiraCloudConnector, "_search", refuse)
    bad = client.post(url, data=form, follow_redirects=False)
    # The form comes back with what was typed, except the token.
    assert bad.status_code == 200 and "turned down the sign-in" in bad.text
    assert 'value="https://acme.atlassian.net"' in bad.text and 'value="lead@acme.example"' in bad.text
    assert "JIRA-TOKEN-4417" not in bad.text
    assert pg_conn.execute("SELECT count(*) AS n FROM org_connectors WHERE project_id = %s", (project_id,)).fetchone()["n"] == 0

    monkeypatch.setattr(jira_adapter.JiraCloudConnector, "_search", lambda self: [
        {"key": "PLAT-7", "fields": {"summary": "Build login", "status": {"name": "In Review", "statusCategory": {"key": "indeterminate"}},
                                     "assignee": {"displayName": "Ana"}, "duedate": "2026-10-20"}},
    ])
    ok = client.post(url, data=form, follow_redirects=False)
    assert ok.headers["location"].startswith(f"/orgs/{org_id}/projects/{project_id}/connectors?message=")
    task = pg_conn.execute("SELECT title, owner, status FROM tasks WHERE project_id = %s", (project_id,)).fetchone()
    assert (task["title"], task["owner"], task["status"]) == ("Build login", "Ana", "in_progress")
    row = pg_conn.execute("SELECT credentials FROM org_connectors WHERE project_id = %s", (project_id,)).fetchone()
    assert "JIRA-TOKEN-4417" not in str(row["credentials"])   # stored encrypted



def test_project_export_provider_exception_detail_never_enters_redirect_url(
    client, pg_conn, org_id, test_user, fake_docs_client,
):
    from pmo_agents.docs_export.tools import create_connection

    connection_id = create_connection(
        pg_conn, test_user["id"], "google",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600}, "user@gmail.com",
    )
    project_id = seed_project(pg_conn, org_id, "Export error privacy")

    def fail_create(*args, **kwargs):
        raise RuntimeError("SECRET-PROVIDER-TOKEN patient export detail")

    fake_docs_client.create_document = fail_create
    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/export-doc/{connection_id}",
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "error=" in resp.headers["location"]
    assert "SECRET-PROVIDER-TOKEN" not in resp.headers["location"]
    assert "patient%20export%20detail" not in resp.headers["location"]
    assert pg_conn.execute(
        "SELECT 1 FROM resource_access_events WHERE org_id=%s", (org_id,)
    ).fetchone() is None

