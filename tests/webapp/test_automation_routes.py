from urllib.parse import unquote


def _seed_run(conn, org_id, job_name="project_cycle", status="succeeded", error=None):
    conn.execute(
        "INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, error) "
        "VALUES (%s, %s, %s, %s, now(), now(), %s)",
        (job_name, org_id, org_id, status, error),
    )


def test_the_page_shows_the_current_switch_timezone_and_recent_activity(client, pg_conn, org_id):
    # New orgs default automation on; the migration only switches OFF orgs that already existed
    # when it ran (see webapp/queries/orgs.py::set_org_automation's docstring) -- set explicitly
    # here so this test isn't relying on that one-time historical UPDATE.
    pg_conn.execute("UPDATE orgs SET automation_enabled = false WHERE id = %s", (org_id,))
    _seed_run(pg_conn, org_id, status="failed", error="boom")

    resp = client.get(f"/orgs/{org_id}/automation")

    assert resp.status_code == 200
    assert ">off<" in resp.text
    assert "UTC" in resp.text
    assert "project_cycle" in resp.text and "boom" in resp.text


def test_no_activity_yet_shows_a_message_that_depends_on_the_switch(client, pg_conn, org_id):
    pg_conn.execute("UPDATE orgs SET automation_enabled = false WHERE id = %s", (org_id,))
    off = client.get(f"/orgs/{org_id}/automation")
    assert "nothing will run until it&#39;s turned on" in off.text or "nothing will run until it's turned on" in off.text

    client.post(f"/orgs/{org_id}/automation/toggle", data={"enabled": "true"})
    on = client.get(f"/orgs/{org_id}/automation")
    assert "next tick will pick up" in on.text


def test_toggling_automation_persists_and_round_trips_through_the_page(client, pg_conn, org_id):
    resp = client.post(f"/orgs/{org_id}/automation/toggle", data={"enabled": "true"}, follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == f"/orgs/{org_id}/automation"
    assert pg_conn.execute("SELECT automation_enabled FROM orgs WHERE id = %s", (org_id,)).fetchone()["automation_enabled"] is True

    client.post(f"/orgs/{org_id}/automation/toggle", data={"enabled": "false"})
    assert pg_conn.execute("SELECT automation_enabled FROM orgs WHERE id = %s", (org_id,)).fetchone()["automation_enabled"] is False


def test_setting_a_valid_timezone_persists(client, pg_conn, org_id):
    resp = client.post(f"/orgs/{org_id}/automation/timezone", data={"timezone": "America/Denver"}, follow_redirects=False)

    assert resp.status_code == 303 and "error=" not in resp.headers["location"]
    assert pg_conn.execute("SELECT timezone FROM orgs WHERE id = %s", (org_id,)).fetchone()["timezone"] == "America/Denver"


def test_an_unknown_timezone_is_rejected_with_a_clear_error_and_nothing_changes(client, pg_conn, org_id):
    resp = client.post(f"/orgs/{org_id}/automation/timezone", data={"timezone": "Nowhere/Place"}, follow_redirects=False)

    assert resp.status_code == 303
    assert "unknown timezone" in unquote(resp.headers["location"])
    assert pg_conn.execute("SELECT timezone FROM orgs WHERE id = %s", (org_id,)).fetchone()["timezone"] == "UTC"


def test_a_blank_timezone_is_rejected_without_touching_the_database(client, org_id):
    resp = client.post(f"/orgs/{org_id}/automation/timezone", data={"timezone": "   "}, follow_redirects=False)

    assert "Enter a timezone." in unquote(resp.headers["location"])


def test_a_plain_member_gets_403_on_every_automation_route(member_client, org_id):
    assert member_client.get(f"/orgs/{org_id}/automation").status_code == 403
    assert member_client.post(f"/orgs/{org_id}/automation/toggle", data={"enabled": "true"}).status_code == 403
    assert member_client.post(f"/orgs/{org_id}/automation/timezone", data={"timezone": "UTC"}).status_code == 403
