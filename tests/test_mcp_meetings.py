from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4
import httpx
import psycopg
from psycopg.rows import dict_row
import pytest
from pmo_agents import mcp_meetings, mcp_messages
from pmo_agents.config import settings
from pmo_agents.meeting_platforms.zoom import ZoomClient
from pmo_agents.meeting_platforms.webex import WebexClient
from pmo_agents.project_members import set_project_member
from scripts.mcp_examples import seed

@pytest.mark.parametrize("provider",["zoom","webex"])
def test_provider_creates_only_the_callers_meeting(provider):
    seen=[]
    def respond(request):
        seen.append(request)
        return httpx.Response(201,json={"id":"meeting","join_url":"https://zoom.us/j/123","webLink":"https://example.webex.com/meeting"})
    client=(ZoomClient if provider=="zoom" else WebexClient)(transport=httpx.MockTransport(respond))
    result=client.create_meeting("token","Review dates","Confirm next steps",datetime(2030,1,1,tzinfo=timezone.utc),30,["owner@example.com"])
    assert result["id"] == "meeting"
    body=json.loads(seen[0].content)
    if provider=="zoom":
        assert seen[0].url.path == "/v2/users/me/meetings"
        assert body["settings"]["waiting_room"] is True and body["duration"]==30
    else:
        assert body["sendEmail"] is True and body["invitees"] == [{"email":"owner@example.com"}]
        assert body["end"] == "2030-01-01T00:30:00Z"

@pytest.mark.parametrize("timeout,invite_timeout", [(False,False),(True,False),(False,True)])
def test_scheduling_is_authorized_once_and_receipts_prevent_duplicates(monkeypatch,timeout,invite_timeout):
    @contextmanager
    def connect():
        with psycopg.connect(settings.test_database_url,row_factory=dict_row) as c:
            yield c
    with connect() as c:
        world=seed(c)
        org,actor=world["org"],world["user"]
        project=world["projects"]["Payments API"]
        set_project_member(c,org,project,actor,"manager")
        finding=str(c.execute("INSERT INTO portfolio_findings(org_id,finding_type,headline,explanation,affected_project_ids) "
            "VALUES(%s,'outcome_follow_up','Check date','Dates differ',%s::jsonb) RETURNING id",(org,json.dumps([project]))).fetchone()["id"])
        client_id="schedule-test-"+str(uuid4())
        c.execute("INSERT INTO mcp_clients(client_id,client_info) VALUES(%s,'{}'::jsonb)",(client_id,))
        grant=c.execute("INSERT INTO mcp_grants(client_id,user_id,org_id,scopes) VALUES(%s,%s,%s,%s) RETURNING id",
                        (client_id,actor,org,["read","decide"])).fetchone()["id"]
    try:
        monkeypatch.setattr(settings,"mcp_decide_enabled",True)
        monkeypatch.setattr(settings,"mcp_decide_org_ids",org)
        monkeypatch.setattr(mcp_meetings.tools,"fetch_connection",lambda *args:{"provider":"zoom"})
        monkeypatch.setattr(mcp_meetings.tools,"get_valid_access_token",lambda *args:"token")
        calls=[]
        class FakeHost:
            def create_meeting(self,*args):
                with connect() as c:
                    assert c.execute("SELECT status FROM mcp_meeting_actions WHERE id=%s",(request,)).fetchone()["status"]=="creating"
                calls.append("create")
                if timeout:
                    raise TimeoutError()
                return dict(id="one",join_url="https://zoom.us/j/123")
            def send_chat_message(self,*args):
                calls.append("invite")
                if invite_timeout:
                    raise TimeoutError()
        monkeypatch.setattr(mcp_messages,"platform_client",lambda _:FakeHost())
        request, connection = str(uuid4()),str(uuid4())
        args=(connect,org,actor,finding,connection,"Review dates","Agenda",(datetime.now(timezone.utc)+timedelta(days=1)).isoformat(),30,"owner@example.com",request)
        first=mcp_meetings.schedule(*args)
        assert first["status"] == ("uncertain" if timeout else "partial" if invite_timeout else "scheduled")
        assert mcp_meetings.schedule(*args)["status"] == first["status"]
        assert calls == (["create"] if timeout else ["create","invite"])
        with connect() as c:
            c.execute("UPDATE mcp_grants SET revoked_at=now() WHERE id=%s",(grant,))
        with pytest.raises(PermissionError):
            mcp_meetings.schedule(*args)
        assert calls.count("create")==1
    finally:
        with connect() as c:
            c.execute("DELETE FROM orgs WHERE id=%s",(org,))
            c.execute("DELETE FROM users WHERE id=%s",(actor,))
            c.execute("DELETE FROM mcp_clients WHERE client_id=%s",(client_id,))
