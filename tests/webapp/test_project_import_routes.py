import re

from pmo_agents.project_import.tools import record_import_lineage, stage_upload
from tests.fixtures.portfolio_fixtures import seed_project

_AGILE_CSV = (
    "Summary,Description,Issue Type\n"
    "Build the login page,First iteration,Story\n"
    "Fix crash on save,,Bug\n"
).encode("utf-8")

_JIRA_AGILE_CSV = (
    "Issue key,Issue Type,Summary\n"
    "PROJ-1,Story,Build the login page\n"
    "PROJ-2,Epic,Redesign onboarding\n"
).encode("utf-8")

_WATERFALL_CSV = (
    "Task,Owner,Status,Due Date,Milestone\n"
    "Design the schema,Jane,In Progress,2026-03-01,No\n"
    "Launch,,Not Started,2026-04-01,Yes\n"
).encode("utf-8")


def _upload_id_from_location(location: str) -> str:
    match = re.search(r"/projects/import/([0-9a-f-]+)/map", location)
    assert match, location
    return match.group(1)


def test_agile_import_creates_finalized_project_and_backlog_items(client, org_id):
    resp = client.post(
        f"/orgs/{org_id}/projects/import/upload",
        data={"import_kind": "new", "mode": "agile", "project_name": "Imported App"},
        files={"file": ("export.csv", _AGILE_CSV, "text/csv")},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    upload_id = _upload_id_from_location(resp.headers["location"])

    map_resp = client.get(f"/orgs/{org_id}/projects/import/{upload_id}/map")
    assert map_resp.status_code == 200
    assert "Summary" in map_resp.text

    confirm_resp = client.post(
        f"/orgs/{org_id}/projects/import/{upload_id}/confirm",
        data={
            "project_name": "Imported App",
            "map_title": "Summary", "map_description": "Description", "map_type": "Issue Type",
        },
        follow_redirects=False,
    )
    assert confirm_resp.status_code == 303
    assert "imported=2" in confirm_resp.headers["location"]

    project_match = re.search(r"/projects/([0-9a-f-]+)\?imported=", confirm_resp.headers["location"])
    project_id = project_match.group(1)

    project_resp = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert project_resp.status_code == 200
    assert "Imported App" in project_resp.text

    backlog_resp = client.get(f"/orgs/{org_id}/projects/{project_id}/backlog")
    assert "Build the login page" in backlog_resp.text
    assert "Fix crash on save" in backlog_resp.text


def test_jira_shaped_file_detected_and_prefills_mapping(client, org_id):
    resp = client.post(
        f"/orgs/{org_id}/projects/import/upload",
        data={"import_kind": "new", "mode": "agile", "project_name": "Jira Import"},
        files={"file": ("jira-export.csv", _JIRA_AGILE_CSV, "text/csv")},
        follow_redirects=False,
    )
    upload_id = _upload_id_from_location(resp.headers["location"])

    map_resp = client.get(f"/orgs/{org_id}/projects/import/{upload_id}/map")
    assert "Detected: Jira export" in map_resp.text
    # The Title field's <select> should have Summary pre-selected.
    assert 'value="Summary" selected' in map_resp.text


def test_waterfall_import_creates_tasks_and_one_milestone(client, org_id):
    resp = client.post(
        f"/orgs/{org_id}/projects/import/upload",
        data={"import_kind": "new", "mode": "waterfall", "project_name": "Waterfall Import"},
        files={"file": ("schedule.csv", _WATERFALL_CSV, "text/csv")},
        follow_redirects=False,
    )
    upload_id = _upload_id_from_location(resp.headers["location"])

    confirm_resp = client.post(
        f"/orgs/{org_id}/projects/import/{upload_id}/confirm",
        data={
            "project_name": "Waterfall Import",
            "map_title": "Task", "map_owner": "Owner", "map_status": "Status",
            "map_due_date": "Due Date", "map_is_milestone": "Milestone",
        },
        follow_redirects=False,
    )
    assert confirm_resp.status_code == 303
    project_match = re.search(r"/projects/([0-9a-f-]+)\?imported=", confirm_resp.headers["location"])
    project_id = project_match.group(1)

    schedule_resp = client.get(f"/orgs/{org_id}/projects/{project_id}/schedule")
    assert "Design the schema" in schedule_resp.text
    assert "Launch" in schedule_resp.text


def test_refresh_updates_existing_rows_by_external_id_not_duplicating(client, org_id):
    first_csv = (
        "Issue key,Summary,Status\nPROJ-9,Original title,Not Started\n"
    ).encode("utf-8")
    resp = client.post(
        f"/orgs/{org_id}/projects/import/upload",
        data={"import_kind": "new", "mode": "waterfall", "project_name": "Refresh Target"},
        files={"file": ("export.csv", first_csv, "text/csv")},
        follow_redirects=False,
    )
    upload_id = _upload_id_from_location(resp.headers["location"])
    confirm_resp = client.post(
        f"/orgs/{org_id}/projects/import/{upload_id}/confirm",
        data={
            "project_name": "Refresh Target",
            "map_title": "Summary", "map_status": "Status", "map_external_id": "Issue key",
        },
        follow_redirects=False,
    )
    project_id = re.search(r"/projects/([0-9a-f-]+)\?imported=", confirm_resp.headers["location"]).group(1)

    second_csv = (
        "Issue key,Summary,Status\nPROJ-9,Updated title,Done\n"
    ).encode("utf-8")
    resp2 = client.post(
        f"/orgs/{org_id}/projects/import/upload",
        data={"import_kind": "refresh", "target_project_id": project_id},
        files={"file": ("export2.csv", second_csv, "text/csv")},
        follow_redirects=False,
    )
    assert resp2.status_code == 303
    upload_id_2 = _upload_id_from_location(resp2.headers["location"])
    confirm_resp_2 = client.post(
        f"/orgs/{org_id}/projects/import/{upload_id_2}/confirm",
        data={"map_title": "Summary", "map_status": "Status", "map_external_id": "Issue key"},
        follow_redirects=False,
    )
    assert confirm_resp_2.status_code == 303
    assert f"/projects/{project_id}?imported=" in confirm_resp_2.headers["location"]

    schedule_resp = client.get(f"/orgs/{org_id}/projects/{project_id}/schedule")
    assert "Updated title" in schedule_resp.text
    assert "Original title" not in schedule_resp.text


def test_refresh_picker_never_lists_intake_built_project(client, pg_conn, org_id):
    imported_id = seed_project(pg_conn, org_id, "Imported One")
    seed_project(pg_conn, org_id, "Intake Built")
    record_import_lineage(pg_conn, imported_id, org_id, "agile", "Jira export")

    resp = client.get(f"/orgs/{org_id}/projects/import")
    assert "Imported One" in resp.text
    assert "Intake Built" not in resp.text


def test_missing_title_mapping_rejected_with_error_and_no_project_created(client, org_id, pg_conn):
    resp = client.post(
        f"/orgs/{org_id}/projects/import/upload",
        data={"import_kind": "new", "mode": "agile", "project_name": "Should Not Exist"},
        files={"file": ("export.csv", _AGILE_CSV, "text/csv")},
        follow_redirects=False,
    )
    upload_id = _upload_id_from_location(resp.headers["location"])

    confirm_resp = client.post(
        f"/orgs/{org_id}/projects/import/{upload_id}/confirm",
        data={"project_name": "Should Not Exist"},  # no map_title
        follow_redirects=False,
    )
    assert confirm_resp.status_code == 303
    assert "error=" in confirm_resp.headers["location"]

    row = pg_conn.execute(
        "SELECT 1 FROM projects WHERE project_name = 'Should Not Exist'"
    ).fetchone()
    assert row is None


def test_too_many_rows_rejected_with_error(client, org_id):
    body = "\n".join(f"Row {i}" for i in range(2005))
    huge_csv = ("Summary\n" + body).encode("utf-8")
    resp = client.post(
        f"/orgs/{org_id}/projects/import/upload",
        data={"import_kind": "new", "mode": "agile", "project_name": "Too Big"},
        files={"file": ("export.csv", huge_csv, "text/csv")},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "error=" in resp.headers["location"]
    assert "/projects/import" in resp.headers["location"]
    assert "/map" not in resp.headers["location"]


def test_import_start_form_404_for_missing_upload_on_map_page(client, org_id):
    resp = client.get(f"/orgs/{org_id}/projects/import/00000000-0000-0000-0000-000000000000/map")
    assert resp.status_code == 404


def test_import_map_page_from_other_org_upload_404(client, pg_conn, org_id):
    other_org_row = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()
    other_org_id = str(other_org_row["id"])
    other_user_row = pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('other@example.com', 'x') RETURNING id"
    ).fetchone()

    upload_id = stage_upload(
        pg_conn, other_org_id, str(other_user_row["id"]), None, "agile", "x.csv", ["Summary"], [], None,
    )
    resp = client.get(f"/orgs/{org_id}/projects/import/{upload_id}/map")
    assert resp.status_code == 404


def test_import_page_org_without_access_returns_403(client):
    resp = client.get("/orgs/00000000-0000-0000-0000-000000000000/projects/import")
    assert resp.status_code == 403


def test_projects_list_links_to_import_page(client, org_id):
    resp = client.get(f"/orgs/{org_id}/projects")
    assert f"/orgs/{org_id}/projects/import" in resp.text


def test_plane_json_preview_then_refresh_from_csv(client, org_id):
    base = f"/orgs/{org_id}/projects/import"
    payload = (b'[{"identifier":"PL-8","project_identifier":"PL","name":"First title",'
               b'"target_date":null,"state_name":"In Progress","comments":["private-note"]}]')
    upload = client.post(
        f"{base}/upload", data={"project_name": "Imported schedule", "mode": "waterfall"},
        files={"file": ("items.json", payload, "application/json")}, follow_redirects=False,
    )
    key = _upload_id_from_location(upload.headers["location"])
    preview = client.get(f"{base}/{key}/map")
    assert "Detected: Plane export" in preview.text
    assert "private-note" not in preview.text
    assert 'value="Identifier" selected' in preview.text
    mapping = {"map_title": "Name", "map_external_id": "Identifier", "map_status": "State Name"}
    created = client.post(f"{base}/{key}/confirm", data={**mapping, "project_name": "Imported schedule"},
                          follow_redirects=False)
    project = re.search(r"/projects/([0-9a-f-]+)\?imported=1", created.headers["location"]).group(1)
    data = b"Identifier,Project Identifier,Name,Target Date,State Name\nPL-8,PL,Revised title,,In Progress\n"
    refresh = client.post(f"{base}/upload", data={"import_kind": "refresh", "target_project_id": project},
                          files={"file": ("items.csv", data, "text/csv")}, follow_redirects=False)
    key = _upload_id_from_location(refresh.headers["location"])
    updated = client.post(f"{base}/{key}/confirm", data=mapping, follow_redirects=False)
    assert f"/projects/{project}?imported=1" in updated.headers["location"]
    page = client.get(f"/orgs/{org_id}/projects/{project}/schedule")
    assert "Revised title" in page.text
    assert "First title" not in page.text
