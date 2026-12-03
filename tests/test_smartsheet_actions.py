import json
from uuid import uuid4
import pytest
from pmo_agents import smartsheet_actions
from pmo_agents.connectors.tools import create_org_connector

def test_only_readable_evidence_and_own_connector_are_used(pg_conn,org_id,member_id,monkeypatch):
    pg_conn.execute("UPDATE user_orgs SET can_access_portfolio=true WHERE org_id=%s AND user_id=%s",(org_id,member_id))
    connector=create_org_connector(pg_conn,org_id,None,"smartsheet_signal","signal",
          config={"owner_user_id":member_id,"sheet_id":"123","region":"us"},credentials={"access_token":"test"})
    message=str(pg_conn.execute("INSERT INTO inbox_messages(org_id,source,body,external_source,external_id,is_personal,owner_user_id) "
         "VALUES(%s,'smartsheet_signal','Due November 21',%s,'9@2026-11-10T10:00:00Z',true,%s) RETURNING id",
         (org_id,connector,member_id)).fetchone()["id"])
    finding=str(pg_conn.execute("INSERT INTO portfolio_findings(org_id,finding_type,headline,explanation,evidence_refs) "
         "VALUES(%s,'outcome_follow_up','Check date','Dates differ',%s::jsonb) RETURNING id",
         (org_id,json.dumps([{"message_id":message}]))).fetchone()["id"])
    calls=[]
    def inspect(config,credentials,email,rows):
        calls.append((config["owner_user_id"],email,rows))
        return {"state":"read_only","can_edit_in_smartsheet":False}
    monkeypatch.setattr(smartsheet_actions.smartsheet_access,"inspect_access",inspect)
    result=smartsheet_actions.check(pg_conn,org_id,member_id,finding)
    assert result["plans"][0]["state"]=="read_only" and calls==[(member_id,"member@example.com",["9"])]
    with pytest.raises(PermissionError):
        smartsheet_actions.check(pg_conn,str(uuid4()),member_id,finding)
    # Even if a different member can read the evidence, the original owner's token is never borrowed.
    other=str(pg_conn.execute("INSERT INTO users(email,password_hash) VALUES('other-access@example.com','x') RETURNING id").fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs(user_id,org_id,can_access_portfolio) VALUES(%s,%s,true)",(other,org_id))
    pg_conn.execute("UPDATE inbox_messages SET is_personal=false,owner_user_id=NULL WHERE id=%s",(message,))
    other_result=smartsheet_actions.check(pg_conn,org_id,other,finding)
    assert other_result["plans"][0]["state"]=="identity_unknown" and len(calls)==1
