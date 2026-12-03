"""The project schedule as phase > deliverable > task: the detail toggle, opening one line, the Gantt /
Table switch, sources on every line, and moving lines."""

from datetime import date

from pmo_agents.schedule.sources import record_task_source
from pmo_agents.schedule.tools import create_task, set_task_parent
from tests.fixtures.portfolio_fixtures import seed_project


def _plan(conn, org_id):
    project_id = seed_project(conn, org_id, "Portal")
    phase = create_task(conn, project_id, "Build phase")
    deliverable = create_task(conn, project_id, "Single sign-on")
    task = create_task(conn, project_id, "SSO login", planned_start_date=date(2026, 10, 1), due_date=date(2026, 10, 14))
    set_task_parent(conn, project_id, deliverable, phase)
    set_task_parent(conn, project_id, task, deliverable)
    record_task_source(conn, task, "jira", "PLAT-412", external_id="PLAT-412", fields=["due_date"])
    return project_id, phase, deliverable, task


def _url(org_id, project_id, query=""):
    return f"/orgs/{org_id}/projects/{project_id}/schedule{query}"


def test_the_detail_toggle_shows_one_level_more_each_step(client, pg_conn, org_id):
    project_id, *_ = _plan(pg_conn, org_id)

    high = client.get(_url(org_id, project_id)).text
    assert "Build phase" in high and "Single sign-on</span>" not in high and "(1 tasks)" in high
    more = client.get(_url(org_id, project_id, "?detail=more")).text
    assert "Single sign-on" in more and "SSO login</span>" not in more
    most = client.get(_url(org_id, project_id, "?detail=all")).text
    assert "SSO login" in most
    assert "Showing 3 of 3 lines" in most


def test_a_single_line_opens_on_top_of_the_level(client, pg_conn, org_id):
    project_id, phase, *_ = _plan(pg_conn, org_id)
    resp = client.get(_url(org_id, project_id, f"?detail=high&open={phase}"))
    assert "Single sign-on" in resp.text and "SSO login</span>" not in resp.text


def test_the_gantt_follows_the_level_and_the_table_view_drops_it(client, pg_conn, org_id):
    project_id, *_ = _plan(pg_conn, org_id)
    gantt = client.get(_url(org_id, project_id, "?detail=all")).text
    assert '<svg class="gantt-svg"' in gantt and "gantt-bar-group" in gantt
    table = client.get(_url(org_id, project_id, "?detail=all&view=table")).text
    assert '<svg class="gantt-svg"' not in table and "SSO login" in table


def test_every_line_lists_its_sources(client, pg_conn, org_id):
    project_id, *_ = _plan(pg_conn, org_id)
    text = client.get(_url(org_id, project_id, "?detail=all")).text
    assert "<b>Jira</b> · PLAT-412" in text
    assert "<b>Added in Ondatrace</b>" in text and "<b>Ondatrace</b>" not in text


def test_someone_elses_personal_email_shows_only_its_kind(client, pg_conn, org_id):
    project_id, _, _, task = _plan(pg_conn, org_id)
    owner = pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('owner@example.com', 'x') RETURNING id").fetchone()["id"]
    connection = pg_conn.execute(
        "INSERT INTO user_email_connections (user_id, provider, access_token) VALUES (%s, 'google', 'x') RETURNING id", (owner,),
    ).fetchone()["id"]
    message = pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, external_id, external_source, is_personal, owner_user_id) "
        "VALUES (%s, 'google_email', 'ceo@example.com', 'Private.', 'e1', %s, true, %s) RETURNING id",
        (org_id, str(connection), owner),
    ).fetchone()["id"]
    record_task_source(pg_conn, task, "google_email", "ceo@example.com", inbox_message_id=str(message))

    text = client.get(_url(org_id, project_id, "?detail=all")).text
    assert "ceo@example.com" not in text
    assert "a person's own email, only they can read it" in text


def test_moving_a_line_and_adding_one_under_a_parent(client, pg_conn, org_id):
    project_id, phase, deliverable, task = _plan(pg_conn, org_id)
    resp = client.post(_url(org_id, project_id, f"/tasks/{task}/parent"), data={"parent_id": ""}, follow_redirects=False)
    assert resp.status_code == 303 and "error" not in resp.headers["location"]
    assert pg_conn.execute("SELECT parent_task_id FROM tasks WHERE id = %s", (task,)).fetchone()["parent_task_id"] is None

    refused = client.post(_url(org_id, project_id, f"/tasks/{phase}/parent"), data={"parent_id": deliverable}, follow_redirects=False)
    assert "error=" in refused.headers["location"]

    client.post(_url(org_id, project_id, "/tasks"), data={"title": "Account linking", "parent_id": deliverable})
    row = pg_conn.execute("SELECT parent_task_id FROM tasks WHERE title = 'Account linking'").fetchone()
    assert str(row["parent_task_id"]) == deliverable


def test_a_flat_schedule_has_no_level_toggles_and_names_sit_beside_the_bars(client, pg_conn, org_id):
    """Without phases every level shows the same lines, so the toggles would do nothing."""
    project_id = seed_project(pg_conn, org_id, "Flat")
    create_task(pg_conn, project_id, "Only task", due_date=date(2026, 10, 1))
    text = client.get(_url(org_id, project_id)).text
    assert 'aria-label="Schedule detail"' not in text
    assert '<title>Only task</title>' in text and 'translate(280, 16) scale(0.72, 1)' in text


def test_the_project_page_leads_with_the_schedule_then_risks(client, pg_conn, org_id):
    project_id, phase, *_ = _plan(pg_conn, org_id)
    text = client.get(f"/orgs/{org_id}/projects/{project_id}").text
    assert 'id="schedule-heading"' in text and "Build phase" in text and "SSO login</span>" not in text
    assert text.index('id="schedule-heading"') < text.index("<h2>Open risks</h2>") < text.index("<h2>Open issues</h2>")
    assert text.index("<h2>Open issues</h2>") < text.index("Run it now")
    # Its toggles and arrows stay on the project page, at the schedule.
    assert f'href="/orgs/{org_id}/projects/{project_id}?detail=all#schedule"' in text
    assert f"/orgs/{org_id}/projects/{project_id}/schedule?detail=high" in text     # Full schedule link

    most = client.get(f"/orgs/{org_id}/projects/{project_id}?detail=all").text
    assert "SSO login" in most and "<b>Jira</b> · PLAT-412" in most


def test_a_project_with_no_schedule_skips_the_section(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Empty")
    assert 'id="schedule-heading"' not in client.get(f"/orgs/{org_id}/projects/{project_id}").text


def test_undated_work_is_listed_whatever_the_level(client, pg_conn, org_id):
    project_id, phase, deliverable, _ = _plan(pg_conn, org_id)
    undated = create_task(pg_conn, project_id, "Write runbook")
    set_task_parent(pg_conn, project_id, undated, deliverable)
    text = client.get(_url(org_id, project_id, "?detail=high")).text
    unscheduled = text[text.index("<h2>Unscheduled</h2>"):]
    assert "Write runbook" in unscheduled and "Build phase" not in unscheduled.split("</section>")[0]
