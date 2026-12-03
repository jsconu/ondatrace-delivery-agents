def _project(pg_conn, org_id, name="Portal"):
    return str(pg_conn.execute(
        "INSERT INTO projects (org_id, project_name, status) VALUES (%s, %s, 'finalized') RETURNING id", (org_id, name),
    ).fetchone()["id"])


VTT = b"WEBVTT\n\n1\n00:00:01.000 --> 00:00:03.000\n<v Leo Park>Launch slips to the 28th.</v>\n"


def test_nothing_is_stored_until_an_owner_turns_it_on(client, pg_conn, org_id):
    page = client.get(f"/orgs/{org_id}/meetings")
    assert page.status_code == 200 and "Turn on meeting analysis" in page.text and "Add a meeting" not in page.text
    resp = client.post(f"/orgs/{org_id}/meetings", data={"title": "Steering", "pasted": "Leo: slip"}, follow_redirects=False)
    assert "error=" in resp.headers["location"]
    assert pg_conn.execute("SELECT count(*) AS n FROM meeting_records").fetchone()["n"] == 0


def test_uploading_a_transcript_queues_it_for_the_chosen_project(client, pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    client.post(f"/orgs/{org_id}/meetings/settings", data={"enabled": "true"})
    resp = client.post(
        f"/orgs/{org_id}/meetings",
        data={"title": "Portal steering", "occurred_on": "2026-10-02", "project_id": project_id},
        files={"file": ("steering.vtt", VTT, "text/vtt")}, follow_redirects=False,
    )
    assert "notice=" in resp.headers["location"]
    m = pg_conn.execute("SELECT status, source, project_id, attribution_method, transcript_text FROM meeting_records").fetchone()
    assert (m["status"], m["source"], str(m["project_id"]), m["attribution_method"]) == ("queued", "upload", project_id, "human")
    assert m["transcript_text"] == "Leo Park: Launch slips to the 28th."
    assert "Waiting to be read" in client.get(f"/orgs/{org_id}/meetings").text


def test_turning_it_off_deletes_waiting_transcripts(client, pg_conn, org_id):
    client.post(f"/orgs/{org_id}/meetings/settings", data={"enabled": "true"})
    client.post(f"/orgs/{org_id}/meetings", data={"title": "Standup", "pasted": "Ana: all good"})
    resp = client.post(f"/orgs/{org_id}/meetings/settings", data={"enabled": "false"}, follow_redirects=False)
    assert "was+deleted" in resp.headers["location"] or "was%20deleted" in resp.headers["location"]
    m = pg_conn.execute("SELECT status, transcript_text FROM meeting_records").fetchone()
    assert (m["status"], m["transcript_text"]) == ("dismissed", None)


def test_members_cannot_turn_it_on_and_projects_access_is_required(member_client, pg_conn, org_id, member_user):
    assert member_client.post(f"/orgs/{org_id}/meetings/settings", data={"enabled": "true"}).status_code == 403
    pg_conn.execute("UPDATE user_orgs SET can_access_projects = false WHERE user_id = %s", (member_user["id"],))
    assert member_client.get(f"/orgs/{org_id}/meetings").status_code == 403


def test_ai_off_upload_waits_for_explicit_assistant_review(client,pg_conn,org_id,monkeypatch):
    from pmo_agents.config import settings
    monkeypatch.setattr(settings,'server_ai_enabled',False)
    client.post(f'/orgs/{org_id}/meetings/settings',data={'enabled':'true'})
    resp=client.post(f'/orgs/{org_id}/meetings',data={'title':'Manual review','pasted':'Testing moves to May 15.'},follow_redirects=False)
    from urllib.parse import unquote
    assert 'Ask your connected assistant' in unquote(resp.headers['location'])
    row=pg_conn.execute('SELECT status,transcript_text FROM meeting_records').fetchone()
    assert row['status']=='queued' and row['transcript_text']=='Testing moves to May 15.'
    page=client.get(f'/orgs/{org_id}/meetings')
    assert 'not analyzed automatically' in page.text and '120,000' in page.text


def test_personal_meeting_metadata_and_actions_stay_with_source_owner(client,pg_conn,org_id,member_user):
    from pmo_agents.meeting_agent.tools import stage_meeting
    pg_conn.execute('UPDATE orgs SET meeting_analysis_enabled=true WHERE id=%s',(org_id,))
    mid=stage_meeting(pg_conn,org_id,'teams','Personal steering title','A confidential discussion.',owner_user_id=str(member_user['id']))
    assert 'Personal steering title' not in client.get(f'/orgs/{org_id}/meetings').text
    pid=_project(pg_conn,org_id)
    assert client.post(f'/orgs/{org_id}/meetings/{mid}/project',data={'project_id':pid}).status_code==404
    assert client.post(f'/orgs/{org_id}/meetings/{mid}/dismiss').status_code==404
    assert pg_conn.execute('SELECT transcript_text FROM meeting_records WHERE id=%s',(mid,)).fetchone()['transcript_text']=='A confidential discussion.'
    from fastapi import Depends, Request
    from webapp.auth import get_current_user,on_user_resolved
    from webapp.deps import get_db
    from webapp.main import app
    original=app.dependency_overrides[get_current_user]
    def as_source_owner(request: Request,conn=Depends(get_db)):
        return on_user_resolved(request,conn,member_user)
    try:
        app.dependency_overrides[get_current_user]=as_source_owner
        assert 'Personal steering title' in client.get(f'/orgs/{org_id}/meetings').text
        assert client.post(f'/orgs/{org_id}/meetings/{mid}/dismiss',follow_redirects=False).status_code==303
    finally:
        app.dependency_overrides[get_current_user]=original


def test_oversized_pasted_transcript_is_rejected_without_truncating(client,pg_conn,org_id):
    client.post(f'/orgs/{org_id}/meetings/settings',data={'enabled':'true'})
    resp=client.post(f'/orgs/{org_id}/meetings',data={'title':'Too long','pasted':'x'*400001},follow_redirects=False)
    assert 'error=' in resp.headers['location']
    assert pg_conn.execute('SELECT count(*) AS n FROM meeting_records').fetchone()['n']==0
