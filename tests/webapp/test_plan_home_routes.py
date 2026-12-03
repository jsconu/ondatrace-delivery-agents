"""Where the plan lives, and work that exists only in Ondatrace. Nothing asks anyone to copy a task
into the other tool: a person says the line is only here, whether it could affect the critical path,
and who can't see it. The risky combination surfaces on Today; if the tool later brings in the same
task, the two merge into one line."""

from datetime import date, timedelta

from pmo_agents.connectors.base import ExternalTask
from pmo_agents.connectors.tools import upsert_task_from_external
from pmo_agents.project_import.tools import upsert_task_from_import
from pmo_agents.project_members import set_project_member
from pmo_agents.schedule.plan_home import resolve_plan_home
from pmo_agents.schedule.tools import create_task, set_task_parent
from tests.fixtures.portfolio_fixtures import seed_project


def _smartsheet(conn, org_id, project_id):
    return str(conn.execute(
        "INSERT INTO org_connectors (org_id, project_id, connector_type, category, display_name) "
        "VALUES (%s, %s, 'smartsheet', 'ppm', 'Portal plan (Smartsheet)') RETURNING id",
        (org_id, project_id),
    ).fetchone()["id"])


def _add(client, org_id, project_id, title, **extra):
    return client.post(
        f"/orgs/{org_id}/projects/{project_id}/schedule/tasks", data={"title": title, **extra}, follow_redirects=False,
    )


def _task(conn, project_id, title):
    return conn.execute(
        "SELECT * FROM tasks WHERE project_id = %s AND title = %s", (project_id, title),
    ).fetchone()


def _task_count(conn, project_id):
    return conn.execute("SELECT count(*) AS n FROM tasks WHERE project_id = %s", (project_id,)).fetchone()["n"]


def _schedule(client, org_id, project_id):
    return client.get(f"/orgs/{org_id}/projects/{project_id}/schedule?detail=all").text


def test_plan_home_defaults_to_the_connected_tool_then_the_file_then_ondatrace(pg_conn, org_id):
    plain = seed_project(pg_conn, org_id, "Plain")
    assert resolve_plan_home(pg_conn, plain)["key"] == "ondatrace"

    imported = seed_project(pg_conn, org_id, "Imported")
    pg_conn.execute(
        "INSERT INTO project_imports (project_id, org_id, mode, source_label) VALUES (%s, %s, 'waterfall', 'MS Project export')",
        (imported, org_id),
    )
    assert resolve_plan_home(pg_conn, imported)["name"] == "MS Project export"

    portal = seed_project(pg_conn, org_id, "Portal")
    connector = _smartsheet(pg_conn, org_id, portal)
    home = resolve_plan_home(pg_conn, portal)
    assert home["key"] == f"connector:{connector}" and home["name"] == "Portal plan (Smartsheet)"


def test_the_add_form_offers_only_in_ondatrace_ticked_when_the_plan_lives_elsewhere(client, pg_conn, org_id):
    portal = seed_project(pg_conn, org_id, "Portal")
    assert 'name="only_in_ondatrace"' not in _schedule(client, org_id, portal)
    assert 'name="critical_path"' in _schedule(client, org_id, portal)

    _smartsheet(pg_conn, org_id, portal)
    text = _schedule(client, org_id, portal)
    assert '<input type="checkbox" name="only_in_ondatrace" value="1" checked>' in text
    assert "not in Portal plan (Smartsheet)" in text


def test_flags_and_who_cant_see_it_show_on_the_line(client, pg_conn, org_id, member_user):
    portal = seed_project(pg_conn, org_id, "Portal")
    _smartsheet(pg_conn, org_id, portal)
    _add(
        client, org_id, portal, "Load-test sign-in", only_in_ondatrace="1", critical_path="1",
        hidden_from_user_ids=[member_user["id"]], hidden_from_teams="Data team, data team ,  Vendor QA",
    )
    row = _task(pg_conn, portal, "Load-test sign-in")
    assert row["only_in_ondatrace"] and row["critical_path"]
    assert list(row["hidden_from_teams"]) == ["Data team", "Vendor QA"]

    text = _schedule(client, org_id, portal)
    assert "Only in Ondatrace" in text and "Could affect the critical path" in text
    assert "Not visible to people working from Portal plan (Smartsheet), member-user, Data team, Vendor QA" in text
    assert "1 task only in Ondatrace could affect the critical path" in text
    task_id = str(row["id"])
    assert f'<a href="?detail=all#line-{task_id}">Load-test sign-in</a>' in text and f'id="line-{task_id}"' in text
    # "Only in Ondatrace" already says where it came from.
    line = text[text.index(f'id="line-{task_id}"'):]
    assert "<b>Added in Ondatrace</b>" not in line.split("</tr>")[0]


def test_the_flags_form_offers_people_as_checkboxes_but_not_yourself(client, pg_conn, org_id, test_user, member_user):
    portal = seed_project(pg_conn, org_id, "Portal")
    text = _schedule(client, org_id, portal)
    assert f'name="hidden_from_user_ids" value="{member_user["id"]}"' in text
    assert f'name="hidden_from_user_ids" value="{test_user["id"]}"' not in text


def test_flags_are_edited_on_work_lines_only(client, pg_conn, org_id):
    portal = seed_project(pg_conn, org_id, "Portal")
    phase = create_task(pg_conn, portal, "Build")
    task = create_task(pg_conn, portal, "SSO login")
    set_task_parent(pg_conn, portal, task, phase)
    text = _schedule(client, org_id, portal)
    assert f'/schedule/tasks/{task}/flags"' in text and f'/schedule/tasks/{phase}/flags"' not in text


def test_a_line_that_is_also_in_the_tool_carries_no_flags(client, pg_conn, org_id):
    portal = seed_project(pg_conn, org_id, "Portal")
    _smartsheet(pg_conn, org_id, portal)
    _add(client, org_id, portal, "Kickoff")     # box unticked: the person will add it there too
    row = _task(pg_conn, portal, "Kickoff")
    assert not row["only_in_ondatrace"] and not row["critical_path"]
    assert "only in Ondatrace could affect" not in _schedule(client, org_id, portal)


def test_editing_a_lines_flags(client, pg_conn, org_id):
    portal = seed_project(pg_conn, org_id, "Portal")
    _smartsheet(pg_conn, org_id, portal)
    _add(client, org_id, portal, "Cutover", only_in_ondatrace="1")
    task_id = str(_task(pg_conn, portal, "Cutover")["id"])
    resp = client.post(
        f"/orgs/{org_id}/projects/{portal}/schedule/tasks/{task_id}/flags",
        data={"only_in_ondatrace": "1", "critical_path": "1", "hidden_from_teams": "Ops"}, follow_redirects=False,
    )
    assert resp.status_code == 303
    row = _task(pg_conn, portal, "Cutover")
    assert row["critical_path"] and list(row["hidden_from_teams"]) == ["Ops"]
    other = seed_project(pg_conn, org_id, "Other")
    assert client.post(f"/orgs/{org_id}/projects/{other}/schedule/tasks/{task_id}/flags", data={}).status_code == 404


def _hidden_critical_plan(conn, org_id, due):
    portal = seed_project(conn, org_id, "Portal")
    _smartsheet(conn, org_id, portal)
    for title, critical, status in (("Load-test sign-in", True, "not_started"), ("Nice to have", False, "not_started"),
                                    ("Finished", True, "done")):
        task = create_task(conn, portal, title, status=status, due_date=due, only_in_ondatrace=True)
        conn.execute("UPDATE tasks SET critical_path = %s WHERE id = %s", (critical, task))
    return portal


def test_a_leader_sees_hidden_critical_work_right_after_portfolio_issues(client, pg_conn, org_id):
    _hidden_critical_plan(pg_conn, org_id, date(2026, 11, 2))
    leader = client.get(f"/orgs/{org_id}/today").text
    section = leader[leader.index("Critical work only in Ondatrace"):]
    assert "Portal</strong>: 1 task" in section and "Load-test sign-in" in section and "Nov 2, 2026" in section
    assert "people working from Portal plan (Smartsheet)" in section
    assert "Nice to have" not in section and "Finished" not in section


def test_a_project_manager_sees_their_own_hidden_critical_work_once(member_client, pg_conn, org_id, member_user):
    portal = _hidden_critical_plan(pg_conn, org_id, date.today() + timedelta(days=60))
    billing = seed_project(pg_conn, org_id, "Billing")
    pg_conn.execute("UPDATE user_orgs SET can_access_portfolio = false WHERE user_id = %s", (member_user["id"],))
    set_project_member(pg_conn, org_id, billing, member_user["id"], "manager")
    assert "Critical work only in Ondatrace" not in member_client.get(f"/orgs/{org_id}/today").text

    set_project_member(pg_conn, org_id, portal, member_user["id"], "manager")
    text = member_client.get(f"/orgs/{org_id}/today").text
    assert "Critical work only in Ondatrace" in text and "Load-test sign-in" in text

    # Due within 14 days: tagged in "Your next 14 days" instead of listed twice.
    pg_conn.execute("UPDATE tasks SET due_date = %s WHERE title = 'Load-test sign-in'", (date.today() + timedelta(days=3),))
    text = member_client.get(f"/orgs/{org_id}/today").text
    assert "Critical work only in Ondatrace" not in text
    assert text.count("Load-test sign-in") == 1 and "Critical, only in Ondatrace" in text


def test_the_tools_sync_merges_into_the_line_and_clears_its_flags(client, pg_conn, org_id):
    portal = seed_project(pg_conn, org_id, "Portal")
    connector = _smartsheet(pg_conn, org_id, portal)
    _add(client, org_id, portal, "Load-test sign-in", only_in_ondatrace="1", critical_path="1", hidden_from_teams="QA")

    task_id, created = upsert_task_from_external(
        pg_conn, portal, connector,
        ExternalTask(external_id="ROW-9", title="load-test sign-in ", owner="Nina", status="In Progress",
                     due_date=date(2026, 11, 5)),
        "in_progress",
    )
    assert created is False and _task_count(pg_conn, portal) == 1
    row = pg_conn.execute("SELECT * FROM tasks WHERE id = %s", (task_id,)).fetchone()
    assert (row["external_id"], row["owner"], row["status"]) == ("ROW-9", "Nina", "in_progress")
    assert not row["only_in_ondatrace"] and list(row["hidden_from_teams"]) == []
    assert row["critical_path"]     # still the person's judgment about the work itself
    # The merge is in the task's history, and a later due date counts as a slip.
    log = {r["field"]: r for r in pg_conn.execute(
        "SELECT field, previous_value, new_value, rationale FROM task_update_log WHERE task_id = %s", (task_id,),
    )}
    assert set(log) == {"owner", "status", "due_date"}
    assert log["due_date"]["new_value"] == "2026-11-05" and "Portal plan (Smartsheet)" in log["due_date"]["rationale"]

    upsert_task_from_external(
        pg_conn, portal, connector, ExternalTask(external_id="ROW-9", title="Load-test sign-in", owner="Nina", status="Done"), "done",
    )
    assert _task_count(pg_conn, portal) == 1
    assert "<b>Smartsheet</b>" in _schedule(client, org_id, portal)


def test_a_file_import_merges_too(client, pg_conn, org_id):
    portal = seed_project(pg_conn, org_id, "Portal")
    pg_conn.execute(
        "INSERT INTO project_imports (project_id, org_id, mode, source_label) VALUES (%s, %s, 'waterfall', 'MS Project export')",
        (portal, org_id),
    )
    _add(client, org_id, portal, "Cutover rehearsal", only_in_ondatrace="1")
    upsert_task_from_import(pg_conn, portal, {"title": "Cutover rehearsal", "external_id": "42"}, source_label="MS Project export")
    assert _task_count(pg_conn, portal) == 1
    assert not _task(pg_conn, portal, "Cutover rehearsal")["only_in_ondatrace"]


def test_two_lines_with_the_same_title_are_not_guessed(client, pg_conn, org_id):
    portal = seed_project(pg_conn, org_id, "Portal")
    connector = _smartsheet(pg_conn, org_id, portal)
    _add(client, org_id, portal, "Review")
    _add(client, org_id, portal, "Review")
    upsert_task_from_external(pg_conn, portal, connector, ExternalTask(external_id="R1", title="Review", owner=None, status="x"), "not_started")
    assert _task_count(pg_conn, portal) == 3


def test_bulk_lines_are_only_here_when_the_plan_lives_elsewhere(client, pg_conn, org_id):
    portal = seed_project(pg_conn, org_id, "Portal")
    _smartsheet(pg_conn, org_id, portal)
    client.post(f"/orgs/{org_id}/projects/{portal}/schedule/tasks/bulk", data={"title[]": ["A", "B"]})
    assert all(r["only_in_ondatrace"] for r in pg_conn.execute("SELECT only_in_ondatrace FROM tasks WHERE project_id = %s", (portal,)))


def test_a_line_from_an_accepted_suggestion_is_not_merged(pg_conn, org_id):
    portal = seed_project(pg_conn, org_id, "Portal")
    connector = _smartsheet(pg_conn, org_id, portal)
    create_task(pg_conn, portal, "Review", from_suggestion=True)
    upsert_task_from_external(pg_conn, portal, connector, ExternalTask(external_id="R1", title="Review", owner=None, status="x"), "not_started")
    assert _task_count(pg_conn, portal) == 2


# `client` and `member_client` share one app, so each test below uses one of them only.
def test_an_owner_chooses_where_the_plan_lives(client, pg_conn, org_id):
    portal = seed_project(pg_conn, org_id, "Portal")
    _smartsheet(pg_conn, org_id, portal)
    resp = client.post(f"/orgs/{org_id}/projects/{portal}/plan-home", data={"plan_home": "ondatrace"}, follow_redirects=False)
    assert resp.status_code == 303 and resolve_plan_home(pg_conn, portal)["key"] == "ondatrace"
    assert 'value="ondatrace" selected' in client.get(f"/orgs/{org_id}/projects/{portal}").text
    refused = client.post(f"/orgs/{org_id}/projects/{portal}/plan-home", data={"plan_home": "connector:nope"}, follow_redirects=False)
    assert "error=" in refused.headers["location"]


def test_only_the_projects_manager_among_members_chooses_it(member_client, pg_conn, org_id, member_user):
    portal = seed_project(pg_conn, org_id, "Portal")
    _smartsheet(pg_conn, org_id, portal)
    assert member_client.post(f"/orgs/{org_id}/projects/{portal}/plan-home", data={"plan_home": "ondatrace"}).status_code == 403
    assert 'name="plan_home"' not in member_client.get(f"/orgs/{org_id}/projects/{portal}").text

    set_project_member(pg_conn, org_id, portal, member_user["id"], "manager")
    assert 'name="plan_home"' in member_client.get(f"/orgs/{org_id}/projects/{portal}").text
    resp = member_client.post(f"/orgs/{org_id}/projects/{portal}/plan-home", data={"plan_home": "ondatrace"}, follow_redirects=False)
    assert resp.status_code == 303 and resolve_plan_home(pg_conn, portal)["key"] == "ondatrace"
