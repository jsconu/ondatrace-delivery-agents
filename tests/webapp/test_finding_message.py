from uuid import uuid4
import json
from pmo_agents import mcp_messages
from pmo_agents.config import settings
from pmo_agents.project_members import set_project_member

def test_website_send_checks_manager_and_grant_before_single_dispatch(client, pg_conn, org_id, test_user, monkeypatch):
    actor = test_user["id"]
    monkeypatch.setattr(settings,"mcp_decide_enabled",True)
    monkeypatch.setattr(settings,"mcp_decide_org_ids",org_id)
    project = str(pg_conn.execute("INSERT INTO projects(org_id,project_name,status) VALUES(%s,'Portal','finalized') RETURNING id",(org_id,)).fetchone()["id"])
    finding = str(pg_conn.execute("INSERT INTO portfolio_findings(org_id,finding_type,headline,explanation,affected_project_ids) "
        "VALUES(%s,'outcome_follow_up','Check the date','Two dates differ',%s::jsonb) RETURNING id",(org_id,json.dumps([project]))).fetchone()["id"])
    connection, request = str(uuid4()), str(uuid4())
    monkeypatch.setattr(mcp_messages,"choices",lambda *args:[dict(id=connection,transport="outlook",label="My Microsoft account")])
    data=dict(connection_id=connection,destination="owner@example.com",subject="Date check",body="Can you confirm November 21?",request_id=request)
    url=f"/orgs/{org_id}/attention/finding/{finding}/send-message"
    assert client.post(url,data=data,follow_redirects=False).status_code == 403
    set_project_member(pg_conn,org_id,project,actor,"manager")
    client_id="web-send-"+str(uuid4())
    pg_conn.execute("INSERT INTO mcp_clients(client_id,client_info) VALUES(%s,'{}'::jsonb)",(client_id,))
    grant=pg_conn.execute("INSERT INTO mcp_grants(client_id,user_id,org_id,scopes) VALUES(%s,%s,%s,%s) RETURNING id",
                         (client_id,actor,org_id,["read","suggest","decide"])).fetchone()["id"]
    dispatches=[]
    def send(connect, org, member, draft_id):
        saved=pg_conn.execute("SELECT * FROM mcp_message_drafts WHERE id=%s",(draft_id,)).fetchone()
        assert saved["body"] == data["body"] and saved["destination"] == data["destination"]
        dispatches.append(draft_id)
        return {"status":"accepted"}
    monkeypatch.setattr(mcp_messages,"send",send)
    assert client.get(f"/orgs/{org_id}/today/items/finding/{finding}").status_code == 200
    assert client.post(url,data=data,follow_redirects=False).status_code == 303
    assert dispatches == [request]
    from pmo_agents import mcp_meetings
    scheduled=[]
    monkeypatch.setattr(mcp_meetings,"schedule",lambda *args: scheduled.append(args) or {"status":"scheduled","join_url":"https://zoom.us/j/123"})
    meeting_data=dict(connection_id=connection,title="Review date",agenda="Confirm date",start_at="2030-01-01T10:00",
                      duration=30,invitees="owner@example.com",request_id=str(uuid4()))
    meeting_url=f"/orgs/{org_id}/attention/finding/{finding}/schedule-meeting"
    assert client.post(meeting_url,data=meeting_data,follow_redirects=False).status_code == 303
    assert len(scheduled) == 1
    # Follow-up OAuth connects only the host account while transcript ingestion stays off.
    from urllib.parse import parse_qs, urlsplit
    from webapp.main import app
    from webapp.deps import get_meeting_platform_clients
    class Host:
        configured=True
        def build_authorize_url(self,state,redirect):
            return "https://zoom.us/oauth/authorize?state="+state
        def exchange_code_for_token(self,*args):
            return {"access_token":"test-token","expires_in":3600}
        def fetch_account_email(self,*args):
            return "host@example.com"
    app.dependency_overrides[get_meeting_platform_clients]=lambda: {"zoom":Host()}
    try:
        connect_url=f"/orgs/{org_id}/meetings/connect/zoom?purpose=follow_up&finding_id={finding}"
        auth=client.get(connect_url,follow_redirects=False)
        assert auth.status_code == 303
        state=parse_qs(urlsplit(auth.headers["location"]).query)["state"][0]
        callback=client.get("/oauth/meetings/zoom/callback",params={"state":state,"code":"test-code"},follow_redirects=False)
        assert callback.status_code == 303
        assert "follow-ups" in callback.headers["location"]
        assert not pg_conn.execute("SELECT meeting_analysis_enabled FROM orgs WHERE id=%s",(org_id,)).fetchone()["meeting_analysis_enabled"]
        assert not pg_conn.execute("SELECT 1 FROM meeting_platform_sync_states WHERE org_id=%s",(org_id,)).fetchone()
    finally:
        app.dependency_overrides.pop(get_meeting_platform_clients,None)
    pg_conn.execute("UPDATE mcp_grants SET revoked_at=now() WHERE id=%s",(grant,))
    assert client.post(url,data={**data,"request_id":str(uuid4())},follow_redirects=False).status_code == 403
    assert dispatches == [request]
    assert client.post(meeting_url,data=meeting_data,follow_redirects=False).status_code == 403
    assert len(scheduled) == 1
