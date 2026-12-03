import json
from pmo_agents import smartsheet_actions
from pmo_agents.connectors.tools import create_org_connector

def test_permission_check_is_readable_only_with_the_original_evidence(client,pg_conn,org_id,test_user,monkeypatch):
    actor=test_user["id"]
    connector=create_org_connector(pg_conn,org_id,None,"smartsheet_signal","signal",
          config={"owner_user_id":actor,"sheet_id":"123","region":"us"},credentials={"access_token":"private-token"})
    message=str(pg_conn.execute("INSERT INTO inbox_messages(org_id,source,body,external_source,external_id,is_personal,owner_user_id) "
         "VALUES(%s,'smartsheet_signal','Due November 21',%s,'9@2026-11-10T10:00:00Z',true,%s) RETURNING id",
         (org_id,connector,actor)).fetchone()["id"])
    finding=str(pg_conn.execute("INSERT INTO portfolio_findings(org_id,finding_type,headline,explanation,evidence_refs) "
         "VALUES(%s,'outcome_follow_up','Check date','Dates differ',%s::jsonb) RETURNING id",
         (org_id,json.dumps([{"message_id":message}]))).fetchone()["id"])
    monkeypatch.setattr(smartsheet_actions.smartsheet_access,"inspect_access",lambda *args:{
        "state":"read_only","name":"Portal plan","can_edit_in_smartsheet":False,"editors":[{"name":"Morgan","email":"owner@example.com","access_level":"OWNER"}]})
    page=client.get(f"/orgs/{org_id}/today/items/finding/{finding}")
    assert page.status_code==200 and "Check Smartsheet access" in page.text
    url=f"/orgs/{org_id}/attention/finding/{finding}/smartsheet-access"
    response=client.get(url)
    assert response.status_code==200 and response.json()["plans"][0]["state"]=="read_only"
    assert "private-token" not in response.text
    pg_conn.execute("UPDATE inbox_messages SET access_mode='restricted',is_personal=false,owner_user_id=NULL WHERE id=%s",(message,))
    assert client.get(url).status_code==404
