"""Sources and Today say when a source's checks are failing (pmo_agents/source_freshness.py)."""


def test_sources_and_today_say_when_a_source_is_broken(client, pg_conn, org_id, test_user):
    from pmo_agents.email_sync import tools

    pg_conn.execute("UPDATE orgs SET automation_enabled = true WHERE id = %s", (org_id,))
    cid = tools.create_connection(pg_conn, test_user["id"], "google",
                                  dict(access_token="a", refresh_token="r", expires_in=3600), "ana@acme.example")
    pg_conn.execute(
        "INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, error) "
        "VALUES ('email_pull', %s, %s, 'failed', now(), now(), 'boom')", (cid, org_id),
    )
    assert "The last check failed; it hasn" in client.get(f"/orgs/{org_id}/sources").text
    assert "Gmail isn&#39;t being checked right now" in client.get(f"/orgs/{org_id}/today").text
