import json
import httpx
import pytest
from pmo_agents.connectors.smartsheet_access import inspect_access

CONFIG={"sheet_id":"123","region":"us"}
CREDENTIALS={"access_token":"test-token"}

def api(level="VIEWER", *, token_email="pm@example.com", locked=False, share_status=200):
    seen=[]
    def respond(request):
        seen.append(request)
        if request.url.path=="/2.0/users/me":
            return httpx.Response(200,json={"email":token_email})
        if request.url.path=="/2.0/sheets/123":
            return httpx.Response(200,json={"id":123,"name":"Portal plan","accessLevel":level,
                "permalink":"https://app.smartsheet.com/sheets/abc","rows":[{"id":9,"lockedForUser":locked}]})
        if request.url.path=="/2.0/shares":
            return httpx.Response(share_status,json={"items":[{"email":"owner@example.com","name":"Morgan","accessLevel":"OWNER"},
                {"email":"reader@example.com","name":"Reader","accessLevel":"VIEWER"},
                {"email":"admin@example.com","name":"Admin","accessLevel":"ADMIN"}]})
        raise AssertionError(request.url)
    return httpx.MockTransport(respond),seen

@pytest.mark.parametrize("level",["VIEWER","COMMENTER"])
def test_read_only_dates_name_only_editors_visible_through_the_callers_api(level):
    transport,seen=api(level)
    result=inspect_access(CONFIG,CREDENTIALS,"pm@example.com",["9"],transport=transport)
    assert result["state"]=="read_only" and result["can_edit_in_smartsheet"] is False
    assert [p["email"] for p in result["editors"]]==["owner@example.com","admin@example.com"]
    assert all(r.method=="GET" for r in seen)

def test_another_persons_token_never_reads_their_sharing_metadata():
    transport,seen=api("OWNER",token_email="admin@example.com")
    result=inspect_access(CONFIG,CREDENTIALS,"pm@example.com",["9"],transport=transport)
    assert result["state"]=="identity_unknown" and not result["can_edit_in_smartsheet"] and not result["editors"]
    assert len(seen)==1

def test_each_check_uses_current_rights_and_a_locked_row_is_restricted():
    for level,locked,state in [("EDITOR",False,"editable"),("EDITOR",True,"restricted"),("VIEWER",False,"read_only")]:
        transport,_=api(level,locked=locked)
        assert inspect_access(CONFIG,CREDENTIALS,"pm@example.com",["9"],transport=transport)["state"]==state

def test_refused_share_list_does_not_invent_an_owner():
    transport,_=api(share_status=403)
    result=inspect_access(CONFIG,CREDENTIALS,"pm@example.com",["9"],transport=transport)
    assert result["state"]=="read_only" and result["editors"]==[]

def test_missing_row_is_not_reported_editable():
    transport,_=api("EDITOR")
    result=inspect_access(CONFIG,CREDENTIALS,"pm@example.com",["999"],transport=transport)
    assert result["state"]=="restricted" and result["can_edit_in_smartsheet"] is False
