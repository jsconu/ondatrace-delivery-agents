from datetime import date

from pmo_agents.entitlements import grant_entitlement
from pmo_agents.schedule.tools import create_dependency, create_milestone, create_task
from tests.fixtures.personas import FakeLLMClient, text_result
from tests.fixtures.portfolio_fixtures import seed_portfolio_report_row, seed_project
from tests.fixtures.status_fixtures import seed_status_report
from webapp.deps import get_llm_client
from webapp.main import app


def _milestone_status(conn, milestone_id):
    return conn.execute(
        "SELECT status FROM project_milestones WHERE id = %s", (milestone_id,)
    ).fetchone()["status"]


def test_project_schedule_view_renders_bars_marker_and_dependency(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_a = create_task(pg_conn, project_id, "Task A", status="done",
                          planned_start_date=date(2026, 1, 1), due_date=date(2026, 1, 10))
    task_b = create_task(pg_conn, project_id, "Task B", status="in_progress",
                          planned_start_date=date(2026, 1, 10), due_date=date(2026, 1, 20))
    create_dependency(pg_conn, org_id, task_b, task_a)
    create_milestone(pg_conn, project_id, "Launch", target_date=date(2026, 1, 20))

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/schedule")
    assert resp.status_code == 200
    assert "Task A" in resp.text
    assert "Task B" in resp.text
    assert "Launch" in resp.text
    assert "gantt-bar-done" in resp.text
    assert "gantt-bar-in_progress" in resp.text
    assert "gantt-milestone" in resp.text
    assert "gantt-dependency" in resp.text


def test_project_schedule_view_svg_is_aria_hidden_with_sr_only_text_alternative(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    create_task(pg_conn, project_id, "Task A", status="done",
                planned_start_date=date(2026, 1, 1), due_date=date(2026, 1, 10))
    create_milestone(pg_conn, project_id, "Launch", target_date=date(2026, 1, 20))

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/schedule")
    assert resp.status_code == 200
    assert '<svg class="gantt-svg" aria-hidden="true"' in resp.text
    assert '<ul class="sr-only">' in resp.text
    assert "Task: Task A, status done" in resp.text
    assert "planned start 2026-01-01" in resp.text
    assert "due 2026-01-10" in resp.text
    assert "Milestone: Launch, status planned, target date 2026-01-20" in resp.text


def test_project_schedule_view_shows_unscheduled_items(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    create_task(pg_conn, project_id, "Undated task")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/schedule")
    assert resp.status_code == 200
    assert "Undated task" in resp.text
    assert "no dates set" in resp.text


def test_project_schedule_view_empty_state(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/schedule")
    assert resp.status_code == 200
    assert "Nothing is scheduled yet" in resp.text


def test_project_schedule_view_bogus_project_id_404(client, org_id):
    resp = client.get(f"/orgs/{org_id}/projects/00000000-0000-0000-0000-000000000000/schedule")
    assert resp.status_code == 404


def test_project_schedule_view_project_from_other_org_404(client, pg_conn, org_id):
    other_org_row = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()
    other_org_id = str(other_org_row["id"])
    other_project_id = seed_project(pg_conn, other_org_id, "Someone Else's Project")

    resp = client.get(f"/orgs/{org_id}/projects/{other_project_id}/schedule")
    assert resp.status_code == 404


def test_create_task_via_form_persists_and_redirects(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/schedule/tasks",
        data={"title": "New task", "owner": "Jane", "status": "not_started",
              "due_date": "2026-05-01", "planned_start_date": "2026-04-01", "backlog_item_id": ""},
    )
    assert resp.status_code == 200  # follows the redirect
    assert "New task" in resp.text

    row = pg_conn.execute("SELECT * FROM tasks WHERE title = 'New task'").fetchone()
    assert row is not None
    assert row["due_date"] == date(2026, 5, 1)


def test_create_tasks_bulk_via_form_creates_only_nonblank_rows(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/schedule/tasks/bulk",
        data={
            "title[]": ["Bulk Task A", "", "Bulk Task B"],
            "owner[]": ["Jane", "", ""],
            "status[]": ["in_progress", "not_started", "not_started"],
            "planned_start_date[]": ["2026-02-01", "", ""],
            "due_date[]": ["2026-03-01", "", ""],
        },
    )
    assert resp.status_code == 200  # follows the redirect
    assert "Bulk Task A" in resp.text
    assert "Bulk Task B" in resp.text

    rows = pg_conn.execute(
        "SELECT title, owner, status, due_date, planned_start_date FROM tasks "
        "WHERE project_id = %s ORDER BY title", (project_id,)
    ).fetchall()
    assert [r["title"] for r in rows] == ["Bulk Task A", "Bulk Task B"]
    assert rows[0]["owner"] == "Jane"
    assert rows[0]["due_date"] == date(2026, 3, 1)
    assert rows[1]["planned_start_date"] is None


def test_create_tasks_bulk_all_blank_redirects_without_error(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/schedule/tasks/bulk",
        data={"title[]": [""], "owner[]": [""], "status[]": ["not_started"],
              "planned_start_date[]": [""], "due_date[]": [""]},
    )
    assert resp.status_code == 200
    count = pg_conn.execute(
        "SELECT count(*) AS c FROM tasks WHERE project_id = %s", (project_id,)
    ).fetchone()["c"]
    assert count == 0


def test_create_tasks_bulk_bogus_project_id_404(client, org_id):
    resp = client.post(
        f"/orgs/{org_id}/projects/00000000-0000-0000-0000-000000000000/schedule/tasks/bulk",
        data={"title[]": ["Task"]},
    )
    assert resp.status_code == 404


def test_create_tasks_bulk_project_from_other_org_404(client, pg_conn, org_id):
    other_org_row = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()
    other_org_id = str(other_org_row["id"])
    other_project_id = seed_project(pg_conn, other_org_id, "Someone Else's Project")

    resp = client.post(
        f"/orgs/{org_id}/projects/{other_project_id}/schedule/tasks/bulk",
        data={"title[]": ["Task"]},
    )
    assert resp.status_code == 404


def test_create_milestone_via_form_persists_and_redirects(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/schedule/milestones",
        data={"name": "Beta launch", "target_date": "2026-06-01", "owner": "Bob", "status": "planned"},
    )
    assert resp.status_code == 200
    assert "Beta launch" in resp.text

    row = pg_conn.execute("SELECT * FROM project_milestones WHERE name = 'Beta launch'").fetchone()
    assert row is not None
    assert row["target_date"] == date(2026, 6, 1)


def test_create_dependency_via_form_persists(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_a = create_task(pg_conn, project_id, "Task A")
    task_b = create_task(pg_conn, project_id, "Task B")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/schedule/dependencies",
        data={"task_id": task_b, "depends_on_task_id": task_a},
    )
    assert resp.status_code == 200

    row = pg_conn.execute(
        "SELECT * FROM task_dependencies WHERE task_id = %s AND depends_on_task_id = %s", (task_b, task_a)
    ).fetchone()
    assert row is not None


def test_create_dependency_via_form_succeeds_for_cross_project_same_org(client, pg_conn, org_id):
    """Phase 36: a dependency may now legitimately cross two different projects in the same org --
    this is what makes cross-project dependency-chain detection possible."""
    project_a = seed_project(pg_conn, org_id, "Project A")
    project_b = seed_project(pg_conn, org_id, "Project B")
    task_a = create_task(pg_conn, project_a, "Task A")
    task_b = create_task(pg_conn, project_b, "Task B")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_a}/schedule/dependencies",
        data={"task_id": task_b, "depends_on_task_id": task_a},
    )
    assert resp.status_code == 200
    assert "flash-error" not in resp.text

    row = pg_conn.execute(
        "SELECT * FROM task_dependencies WHERE task_id = %s AND depends_on_task_id = %s", (task_b, task_a)
    ).fetchone()
    assert row is not None


def test_create_dependency_via_form_rejects_cross_org_tasks_with_flash_error(client, pg_conn, org_id):
    other_org_row = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()
    other_org_id = str(other_org_row["id"])
    project_a = seed_project(pg_conn, org_id, "Project A")
    project_b = seed_project(pg_conn, other_org_id, "Project B")
    task_a = create_task(pg_conn, project_a, "Task A")
    task_b = create_task(pg_conn, project_b, "Task B")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_a}/schedule/dependencies",
        data={"task_id": task_b, "depends_on_task_id": task_a},
    )
    assert resp.status_code == 200
    assert "flash-error" in resp.text


def test_project_schedule_view_shows_org_wide_task_picker(client, pg_conn, org_id):
    project_a = seed_project(pg_conn, org_id, "Project A")
    project_b = seed_project(pg_conn, org_id, "Project B")
    create_task(pg_conn, project_a, "Task in A")
    create_task(pg_conn, project_b, "Task in B")

    resp = client.get(f"/orgs/{org_id}/projects/{project_a}/schedule")
    assert resp.status_code == 200
    assert "Project B" in resp.text
    assert "Task in B" in resp.text


def test_portfolio_schedule_view_lists_milestones_without_diamond_markers(client, pg_conn, org_id):
    """Per the user's own "I only want solid color bars ... purple diamonds" feedback, the
    portfolio-level Gantt no longer renders a gantt-milestone marker at all -- milestone info
    still surfaces, just as plain text next to the project's bar, not a shape on the chart. The
    per-project Schedule page's own Gantt (a different, later feature) is untouched and keeps its
    diamond markers -- that complaint was specifically about the portfolio-level rollup."""
    project_id = seed_project(pg_conn, org_id, "Project One")
    create_milestone(pg_conn, project_id, "Launch", target_date=date(2026, 6, 1))

    resp = client.get(f"/orgs/{org_id}/portfolio")
    assert resp.status_code == 200
    assert "Project One" in resp.text
    assert "gantt-milestone" not in resp.text
    assert "Launch" in resp.text
    assert "Jun 1, 2026" in resp.text


def test_portfolio_schedule_view_also_renders_health_content_with_no_extra_click(client, pg_conn, org_id):
    """Per the user's own "portfolio health should be merged with the main portfolio subtab, no
    need to click down one level" feedback -- the same Health/Attention/Top-risks content the
    standalone /portfolio/health page shows now appears directly on the main /portfolio page too,
    each in its own collapsible <details> section."""
    project_id = seed_project(pg_conn, org_id, "Widget Launch")
    health = {
        "on_track": {"count": 1, "pct": 0.5}, "at_risk": {"count": 1, "pct": 0.5},
        "off_track": {"count": 0, "pct": 0.0}, "insufficient_data": {"count": 0, "pct": 0.0},
        "stale_no_recent_data": {"count": 0, "pct": 0.0}, "total_projects": 2,
    }
    attention_needed = [
        {"project_id": project_id, "project_name": "Widget Launch", "score": 42, "reasons": ["at_risk (weight 15)"]}
    ]
    seed_portfolio_report_row(
        pg_conn, org_id, portfolio_health=health, attention_needed=attention_needed, trend="degrading",
    )

    resp = client.get(f"/orgs/{org_id}/portfolio")
    assert resp.status_code == 200
    assert "Rollup &amp; reports" in resp.text
    assert "degrading" in resp.text
    assert "Widget Launch" in resp.text
    assert 'action="/orgs/%s/portfolio/run-scan"' % org_id in resp.text
    # The standalone health page still works too, unmerged/unremoved -- just no longer the only
    # way to see this content.
    follow = client.get(f"/orgs/{org_id}/portfolio/health")
    assert follow.status_code == 200
    assert "Widget Launch" in follow.text


def test_portfolio_schedule_view_has_a_generate_report_shortcut(client, org_id):
    """Per the user's own "I would pull the generate reports button to the main Portfolio
    subtab" feedback -- a one-click generate-report form now lives on the merged page too, not
    only on the separate Reports & Comms page."""
    resp = client.get(f"/orgs/{org_id}/portfolio")
    assert resp.status_code == 200
    assert 'action="/orgs/%s/portfolio/reports/generate"' % org_id in resp.text
    assert "Draft a report" in resp.text


def test_portfolio_run_scan_from_the_merged_page_redirects_back_to_it(client, pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "portfolio")
    seed_project(pg_conn, org_id, "Widget Launch")

    fake_llm = FakeLLMClient([text_result("nothing to report")])
    app.dependency_overrides[get_llm_client] = lambda: fake_llm
    try:
        resp = client.post(
            f"/orgs/{org_id}/portfolio/run-scan", data={"next": f"/orgs/{org_id}/portfolio"},
            follow_redirects=False,
        )
    finally:
        del app.dependency_overrides[get_llm_client]

    assert resp.status_code == 303
    assert resp.headers["location"] == f"/orgs/{org_id}/portfolio"


def test_portfolio_schedule_view_shows_gridlines_and_assigned_pm(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    create_milestone(pg_conn, project_id, "Launch", target_date=date(2026, 6, 1))
    pg_conn.execute(
        "INSERT INTO project_stakeholders (project_id, name, role) VALUES (%s, %s, %s)",
        (project_id, "Jane Doe", "Project Manager"),
    )

    resp = client.get(f"/orgs/{org_id}/portfolio")
    assert resp.status_code == 200
    assert "gantt-gridline" in resp.text
    assert "Project One (Jane Doe)" in resp.text


def test_portfolio_schedule_view_svg_is_aria_hidden_and_list_shows_milestone_dates(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    create_milestone(pg_conn, project_id, "Launch", target_date=date(2026, 6, 1))

    resp = client.get(f"/orgs/{org_id}/portfolio")
    assert resp.status_code == 200
    assert '<svg class="gantt-svg" aria-hidden="true"' in resp.text
    assert "Launch (Jun 1, 2026)" in resp.text


def test_portfolio_schedule_view_empty_state(client, pg_conn, org_id):
    seed_project(pg_conn, org_id, "Project One")

    resp = client.get(f"/orgs/{org_id}/portfolio")
    assert resp.status_code == 200
    # Deliberately updated: the empty state now covers "no schedule either", not just milestones.
    assert "No active project in this org has a schedule or milestones yet." in resp.text


def test_portfolio_schedule_view_renders_a_solid_bar_spanning_all_task_dates(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    create_task(
        pg_conn, project_id, "Design", owner="Jane",
        planned_start_date=date(2026, 1, 1), due_date=date(2026, 2, 1),
    )
    create_task(
        pg_conn, project_id, "Build", owner="Bob",
        planned_start_date=date(2026, 2, 1), due_date=date(2026, 3, 1),
    )
    seed_status_report(pg_conn, project_id, "on_track")

    resp = client.get(f"/orgs/{org_id}/portfolio")
    assert resp.status_code == 200
    assert "gantt-bar-on_track" in resp.text
    # The bar spans the full pooled range across both tasks (2026-01-01 to 2026-03-01), and shows
    # a humanized status plus the project's own PM/owner text, not raw snake_case. Checked as one
    # exact combined string (not just substring presence anywhere on the page) -- catches a real
    # bug found live: compute_timeline_layout strips a bar's "start"/"end" keys once it uses them
    # for positioning, so a template reading row.bars[0].start/.end back would silently render
    # blank even though the overall page-level date-range text (a different value) still showed
    # dates, letting a substring-only assertion pass by coincidence.
    assert "Jan 1, 2026 to Mar 1, 2026" in resp.text
    assert "On Track" in resp.text


def test_portfolio_schedule_view_project_with_a_milestone_but_no_task_dates_has_no_bar(client, pg_conn, org_id):
    # A project with a milestone (so it lands in positioned_rows via the marker) but no dated
    # tasks -- exercises the "no bar" branch of the per-project list line, distinct from a fully
    # unscheduled project (which lands in the separate "Not yet scheduled" section instead).
    project_id = seed_project(pg_conn, org_id, "Project One")
    create_milestone(pg_conn, project_id, "Launch", target_date=date(2026, 6, 1))
    create_task(pg_conn, project_id, "Undated task", owner="Jane")  # no planned_start_date/due_date

    resp = client.get(f"/orgs/{org_id}/portfolio")
    assert resp.status_code == 200
    assert "gantt-bar" not in resp.text
    assert "Project One" in resp.text
    assert "no schedule built yet" in resp.text


def test_portfolio_schedule_view_fully_unscheduled_project_appears_in_not_yet_scheduled_section(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project Two")
    create_task(pg_conn, project_id, "Undated task", owner="Jane")  # no dates, no milestone either

    resp = client.get(f"/orgs/{org_id}/portfolio")
    assert resp.status_code == 200
    assert "Not yet scheduled" in resp.text
    assert "Project Two" in resp.text


def test_update_milestone_status_route_persists_and_creates_success_notification(
    client, pg_conn, org_id, fake_email_sender,
):
    project_id = seed_project(pg_conn, org_id, "Project One")
    milestone_id = create_milestone(pg_conn, project_id, "Launch", status="planned")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/schedule/milestones/{milestone_id}/status",
        data={"status": "completed"},
    )
    assert resp.status_code == 200  # follows the redirect
    assert _milestone_status(pg_conn, milestone_id) == "completed"
    notif = pg_conn.execute(
        "SELECT kind FROM notifications WHERE milestone_id = %s", (milestone_id,)
    ).fetchone()
    assert notif["kind"] == "milestone_success"

    assert len(fake_email_sender.sent) == 1
    to_addresses, subject, _body = fake_email_sender.sent[0]
    assert to_addresses == ["test-user@example.com"]
    assert "Launch" in subject


def test_update_milestone_status_route_no_notification_for_non_done_transition(
    client, pg_conn, org_id, fake_email_sender,
):
    project_id = seed_project(pg_conn, org_id, "Project One")
    milestone_id = create_milestone(pg_conn, project_id, "Launch", status="planned")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/schedule/milestones/{milestone_id}/status",
        data={"status": "at_risk"},
    )
    assert resp.status_code == 200
    assert _milestone_status(pg_conn, milestone_id) == "at_risk"
    count = pg_conn.execute(
        "SELECT count(*) AS n FROM notifications WHERE milestone_id = %s", (milestone_id,)
    ).fetchone()["n"]
    assert count == 0
    assert fake_email_sender.sent == []


def test_update_milestone_status_route_redirects_with_confetti_trigger_only_on_real_completion(
    client, pg_conn, org_id, fake_email_sender,
):
    project_id = seed_project(pg_conn, org_id, "Project One")
    done_milestone_id = create_milestone(pg_conn, project_id, "Launch", status="planned")
    non_done_milestone_id = create_milestone(pg_conn, project_id, "Design sign-off", status="planned")
    url = f"/orgs/{org_id}/projects/{project_id}/schedule"

    resp = client.post(
        f"{url}/milestones/{done_milestone_id}/status", data={"status": "completed"}, follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == f"{url}?milestone_completed=1"

    resp = client.post(
        f"{url}/milestones/{non_done_milestone_id}/status", data={"status": "at_risk"}, follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == url


def test_update_milestone_status_route_bogus_milestone_id_shows_error(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/schedule/milestones/00000000-0000-0000-0000-000000000000/status",
        data={"status": "completed"},
    )
    assert resp.status_code == 200
    assert "flash-error" in resp.text


def test_schedule_page_shows_calendar_connect_prompt_when_none_connected(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/schedule")
    assert resp.status_code == 200
    assert "Connect a calendar" in resp.text
    assert "Sync milestones to my calendar" not in resp.text


def test_sync_calendar_route_requires_a_connection_first(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    create_milestone(pg_conn, project_id, "Launch", target_date=date(2026, 10, 15))

    resp = client.post(f"/orgs/{org_id}/projects/{project_id}/schedule/sync-calendar", follow_redirects=False)
    assert resp.status_code == 303
    assert "error=" in resp.headers["location"]


def test_sync_calendar_route_pushes_dated_milestones(client, pg_conn, org_id, test_user, fake_calendar_client):
    from pmo_agents.calendar_sync.tools import create_connection

    create_connection(
        pg_conn, test_user["id"], "google",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600}, "user@gmail.com",
    )
    project_id = seed_project(pg_conn, org_id, "Project One")
    create_milestone(pg_conn, project_id, "Launch", target_date=date(2026, 10, 15))
    create_milestone(pg_conn, project_id, "No date yet")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/schedule")
    assert "Sync milestones to my calendar" in resp.text

    resp = client.post(f"/orgs/{org_id}/projects/{project_id}/schedule/sync-calendar", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/orgs/{org_id}/projects/{project_id}/schedule?calendar_synced=1"

    assert len(fake_calendar_client.created_events) == 1
    assert fake_calendar_client.created_events[0]["title"] == "Launch"

    resp = client.get(resp.headers["location"])
    assert "Synced 1 milestone(s) to your calendar." in resp.text


def test_sync_calendar_route_bogus_project_404s(client, org_id):
    resp = client.post(
        f"/orgs/{org_id}/projects/00000000-0000-0000-0000-000000000000/schedule/sync-calendar",
    )
    assert resp.status_code == 404


def test_portfolio_summary_lists_each_project_with_findings_budget_and_due_date(client, pg_conn, org_id):
    """The Portfolio page leads with the demo-style summary: tiles, then one row per project with
    its budget against spend, its due date, and the same open findings Today shows."""
    from pmo_agents.portfolio_intelligence.contradictions import (
        detect_proposal_contradictions,
        promote_open_contradictions_to_attention,
    )
    from pmo_agents.state_change_proposals import create_state_change_proposal

    launch = seed_project(pg_conn, org_id, "Widget Launch")
    seed_project(pg_conn, org_id, "Quiet Project")
    pg_conn.execute(
        "UPDATE projects SET budget_amount = 120000, target_completion_date = '2099-10-13' WHERE id = %s",
        (launch,),
    )
    for value in ("2099-10-13", "2099-10-20"):
        create_state_change_proposal(
            pg_conn, org_id=org_id, project_id=launch, target_type="project",
            field_name="target_completion_date", proposed_value=value, rationale="x", evidence_refs=[],
        )
    detect_proposal_contradictions(pg_conn, org_id)
    promote_open_contradictions_to_attention(pg_conn, org_id)

    resp = client.get(f"/orgs/{org_id}/portfolio")
    assert resp.status_code == 200
    assert "2 active projects" in resp.text
    assert "$120K" in resp.text  # the approved-budget tile and the row's "$0 of $120K"
    assert "$0 of $120K" in resp.text
    assert "Oct 13, 2099" in resp.text
    assert "Needs a decision" in resp.text
    assert "3 findings" in resp.text
    assert "need a health update" in resp.text  # neither project has a recent analysis
    assert "Not analyzed" in resp.text

