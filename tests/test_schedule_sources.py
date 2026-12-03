"""Every path that writes a task records where it came from (migration 066, schedule/sources.py),
and a personal mailbox's details stay with its owner when the line is shown."""

from datetime import date

from pmo_agents.connectors.base import ExternalTask
from pmo_agents.connectors.tools import upsert_task_from_external
from pmo_agents.project_import.tools import link_imported_hierarchy, upsert_task_from_import
from pmo_agents.schedule.sources import fetch_task_sources, record_task_source
from pmo_agents.schedule.tools import create_task, set_task_parent
from pmo_agents.state_change_execution import accept_state_change_proposal
from pmo_agents.state_change_proposals import create_state_change_proposal
from tests.fixtures.portfolio_fixtures import seed_project


def _sources(conn, org_id, task_id, viewer=None):
    return fetch_task_sources(conn, org_id, [task_id], viewer).get(task_id, [])


def _user(conn, email):
    return str(conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)).fetchone()["id"])


def _personal_email(conn, org_id, owner_id, body="Board wants the launch moved."):
    conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s) ON CONFLICT DO NOTHING", (owner_id, org_id))
    connection_id = conn.execute(
        "INSERT INTO user_email_connections (user_id, provider, access_token) VALUES (%s, 'google', 'x') RETURNING id",
        (owner_id,),
    ).fetchone()["id"]
    return str(conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, external_id, external_source, is_personal, owner_user_id) "
        "VALUES (%s, 'google_email', 'ceo@example.com', %s, 'ext-1', %s, true, %s) RETURNING id",
        (org_id, body, str(connection_id), owner_id),
    ).fetchone()["id"])


def test_a_task_added_in_ondatrace_says_so(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Atlas")
    task_id = create_task(pg_conn, project_id, "Draft the plan")
    [src] = _sources(pg_conn, org_id, task_id)
    assert (src["name"], src["label"]) == ("Ondatrace", "Added in Ondatrace")


def test_a_connector_synced_task_records_its_tool_and_key_once(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Atlas")
    connector_id = str(pg_conn.execute(
        "INSERT INTO org_connectors (org_id, project_id, connector_type, category) VALUES (%s, %s, 'jira', 'ppm') RETURNING id",
        (org_id, project_id),
    ).fetchone()["id"])
    ext = ExternalTask(external_id="PLAT-412", title="SSO token service", owner="Priya", status="in_progress",
                       due_date=date(2026, 10, 21), planned_start_date=None)
    task_id, _ = upsert_task_from_external(pg_conn, project_id, connector_id, ext, "in_progress")
    upsert_task_from_external(pg_conn, project_id, connector_id, ext, "in_progress")
    [src] = _sources(pg_conn, org_id, task_id)
    assert (src["name"], src["label"]) == ("Jira", "PLAT-412")
    assert "due_date" in src["fields"]


def test_a_file_import_records_the_file_and_links_outline_levels(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Atlas")
    rows = [("1", "Build", 1), ("2", "API", 2), ("3", "Token service", 3), ("4", "Load test", 3), ("5", "Launch", 1)]
    imported = []
    for ext_id, title, level in rows:
        task_id, _ = upsert_task_from_import(pg_conn, project_id, {"title": title, "external_id": ext_id}, "MS Project export")
        imported.append({"task_id": task_id, "external_id": ext_id, "parent_id": None, "outline_level": level})

    assert link_imported_hierarchy(pg_conn, project_id, imported) == 3
    parents = {r["title"]: r["parent"] for r in pg_conn.execute(
        "SELECT t.title, p.title AS parent FROM tasks t LEFT JOIN tasks p ON p.id = t.parent_task_id WHERE t.project_id = %s",
        (project_id,),
    ).fetchall()}
    assert parents == {"Build": None, "API": "Build", "Token service": "API", "Load test": "API", "Launch": None}
    [src] = _sources(pg_conn, org_id, imported[2]["task_id"])
    assert (src["name"], src["label"]) == ("File import", "MS Project export · 3")


def test_an_import_can_link_parents_by_id(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Atlas")
    a, _ = upsert_task_from_import(pg_conn, project_id, {"title": "Phase", "external_id": "P1"})
    b, _ = upsert_task_from_import(pg_conn, project_id, {"title": "Task", "external_id": "T1"})
    link_imported_hierarchy(pg_conn, project_id, [
        {"task_id": a, "external_id": "P1", "parent_id": None, "outline_level": None},
        {"task_id": b, "external_id": "T1", "parent_id": "P1", "outline_level": None},
    ])
    assert str(pg_conn.execute("SELECT parent_task_id FROM tasks WHERE id = %s", (b,)).fetchone()["parent_task_id"]) == a


def test_an_accepted_change_records_the_message_behind_it(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Atlas")
    task_id = create_task(pg_conn, project_id, "Cutover", status="in_progress")
    message_id = str(pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body) VALUES (%s, 'meeting_transcript', 'Readiness meeting', 'Cutover is done.') RETURNING id",
        (org_id,),
    ).fetchone()["id"])
    proposal_id = create_state_change_proposal(
        pg_conn, org_id=org_id, project_id=project_id, target_type="task", target_id=task_id, field_name="status",
        current_value="in_progress", proposed_value="done", rationale="Meeting said so.",
        evidence_refs=[{"source": "meeting_transcript", "message_id": message_id}],
    )
    accept_state_change_proposal(pg_conn, org_id, proposal_id, reviewed_by="pat")
    names = [(s["name"], s["label"], s["fields"]) for s in _sources(pg_conn, org_id, task_id)]
    assert ("Meeting", "Readiness meeting", ["status"]) in names


def test_a_personal_email_source_shows_its_details_only_to_its_owner(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Atlas")
    owner, other = _user(pg_conn, "owner@example.com"), _user(pg_conn, "other@example.com")
    task_id = create_task(pg_conn, project_id, "Launch")
    record_task_source(pg_conn, task_id, "google_email", "ceo@example.com",
                       inbox_message_id=_personal_email(pg_conn, org_id, owner), fields=["due_date"])

    theirs = [s for s in _sources(pg_conn, org_id, task_id, owner) if s["source"] == "google_email"][0]
    others = [s for s in _sources(pg_conn, org_id, task_id, other) if s["source"] == "google_email"][0]
    background = [s for s in _sources(pg_conn, org_id, task_id, None) if s["source"] == "google_email"][0]
    assert theirs["label"] == "ceo@example.com" and not theirs["restricted"]
    assert others["label"] is None and others["restricted"] and others["name"] == "Gmail"
    assert background["restricted"]


def test_moving_a_line_is_checked(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Atlas")
    phase = create_task(pg_conn, project_id, "Build")
    task = create_task(pg_conn, project_id, "Token service")
    assert set_task_parent(pg_conn, project_id, task, phase) == {"updated": True}
    assert "own sub-lines" in set_task_parent(pg_conn, project_id, phase, task)["error"]
    other_project = seed_project(pg_conn, org_id, "Other")
    stranger = create_task(pg_conn, other_project, "Elsewhere")
    assert set_task_parent(pg_conn, project_id, stranger, phase)["updated"] is False
