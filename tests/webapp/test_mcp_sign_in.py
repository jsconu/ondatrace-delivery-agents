"""Per-person sign-in for the MCP server over HTTPS, end to end: an assistant registers, the person
approves it on Ondatrace, the assistant exchanges the code (PKCE) and calls tools as that person."""
import base64
import hashlib
import json
import re
import secrets
from contextlib import contextmanager
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

import webapp.main as main
from pmo_agents import mcp_auth

REDIRECT = "http://localhost:5555/callback"
RESOURCE = "http://localhost:8000/mcp"


@pytest.fixture
def web(client, pg_conn, monkeypatch):
    """A test client that runs the app's lifespan (the MCP session manager), with the sign-in storage
    and the tools on the test transaction."""
    @contextmanager
    def same_conn():
        yield pg_conn

    monkeypatch.setattr(main.mcp_http.provider, "_connect", same_conn)
    monkeypatch.setattr(main.mcp_http, "_db_connect", same_conn)
    with TestClient(main.app) as c:
        yield c


def _pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def _register(web):
    resp = web.post("/register", json={"redirect_uris": [REDIRECT], "client_name": "Test Assistant",
                                       "token_endpoint_auth_method": "none"})
    assert resp.status_code == 201, resp.text
    return resp.json()["client_id"]


def _start(web, client_id, scope=None):
    verifier, challenge = _pkce()
    resp = web.get("/authorize", params={
        "response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT, "state": "xyz",
        "code_challenge": challenge, "code_challenge_method": "S256", "resource": RESOURCE,
        **({"scope": scope} if scope else {}),
    }, follow_redirects=False)
    assert resp.status_code == 302, resp.text
    return urlsplit(resp.headers["location"]).path, verifier


def _approve(web, approve_path, org_id, suggest=True):
    data = {"decision": "approve", "org_id": org_id}
    if suggest:
        data["suggest"] = "yes"
    resp = web.post(approve_path, data=data, follow_redirects=False)
    assert resp.status_code == 303
    back = urlsplit(resp.headers["location"])
    assert f"{back.scheme}://{back.netloc}{back.path}" == REDIRECT
    query = parse_qs(back.query)
    assert query["state"] == ["xyz"]
    return query["code"][0]


def _tokens(web, client_id, code, verifier):
    resp = web.post("/token", data={"grant_type": "authorization_code", "resource": RESOURCE, "code": code, "redirect_uri": REDIRECT,
                                    "client_id": client_id, "code_verifier": verifier})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _connect(web, org_id, suggest=True):
    client_id = _register(web)
    approve_path, verifier = _start(web, client_id)
    return client_id, _tokens(web, client_id, _approve(web, approve_path, org_id, suggest), verifier)


def _call(web, token, name, arguments=None):
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream",
               "Content-Type": "application/json"}
    init = web.post("/mcp", headers=headers, json={
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}})
    if init.status_code != 200:
        return init
    version = init.json()["result"]["protocolVersion"]
    resp = web.post("/mcp", headers={**headers, "MCP-Protocol-Version": version}, json={
        "jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": name, "arguments": arguments or {}}})
    return resp


def _result(resp):
    assert resp.status_code == 200, resp.text
    return json.loads(resp.json()["result"]["content"][0]["text"])


def test_discovery_points_assistants_to_ondatrace_sign_in(web):
    meta = web.get("/.well-known/oauth-protected-resource/mcp").json()
    assert meta["resource"].rstrip("/") == RESOURCE and meta["authorization_servers"]
    # Advertising only "read" here would stop assistants from ever asking to suggest.
    assert meta.get("scopes_supported") in (None, ["read", "suggest"])
    server = web.get("/.well-known/oauth-authorization-server").json()
    assert server["registration_endpoint"].endswith("/register") and "S256" in server["code_challenge_methods_supported"]
    unsigned = web.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert unsigned.status_code == 401 and "resource_metadata" in unsigned.headers["www-authenticate"]


def test_an_approved_assistant_acts_as_that_person(web, pg_conn, org_id, test_user):
    approve_path, _ = _start(web, _register(web))
    page = web.get(approve_path)
    assert "Connect <bdi>Test Assistant</bdi> to Ondatrace?" in page.text and "localhost" in page.text
    assert page.headers["x-frame-options"] == "DENY"

    _, tokens = _connect(web, org_id)

    assert tokens["scope"] == "read suggest" and tokens["refresh_token"]
    projects = _result(_call(web, tokens["access_token"], "list_projects"))
    assert projects["projects"] == []
    added = _result(_call(web, tokens["access_token"], "add_signal", {"text": "UAT moved to Nov 15."}))
    assert added["added"]
    raw = pg_conn.execute("SELECT count(*) AS n FROM mcp_tokens WHERE token_hash = %s",
                          (tokens["access_token"],)).fetchone()["n"]
    assert raw == 0  # only hashes are stored
    grants = mcp_auth.list_grants(pg_conn, test_user["id"])
    assert [g["client_name"] for g in grants] == ["Test Assistant"] and grants[0]["last_used_at"]


def test_an_assistant_that_asks_only_to_read_still_lets_the_person_choose_more(web, org_id):
    """Claude registers and asks for "read" only, so the person's choice on this page, not the request, decides:
    Suggest starts ticked (Claude sets up the project and saves updates), and unticking it grants reading only."""
    approve_path, verifier = _start(web, (client := _register(web)), scope="read")
    page = web.get(approve_path).text
    assert "Read what you can see" in page and 'name="suggest"' in page
    assert "checked" in re.search(r'<input type="checkbox" name="suggest"[^>]*>', page).group(0)
    code = _approve(web, approve_path, org_id, suggest=False)
    assert _tokens(web, client, code, verifier)["scope"] == "read"
    approve_path, verifier = _start(web, (client := _register(web)), scope="read")
    code = _approve(web, approve_path, org_id, suggest=True)
    assert _tokens(web, client, code, verifier)["scope"] == "read suggest"


def test_read_only_approval_blocks_suggestions(web, org_id):
    _, tokens = _connect(web, org_id, suggest=False)
    assert tokens["scope"] == "read"
    assert "read only" in _result(_call(web, tokens["access_token"], "add_signal", {"text": "x"}))["error"]
    assert "projects" in _result(_call(web, tokens["access_token"], "list_projects"))


def test_a_code_works_once_and_needs_the_right_verifier(web, org_id):
    client_id = _register(web)
    approve_path, verifier = _start(web, client_id)
    code = _approve(web, approve_path, org_id)
    wrong = web.post("/token", data={"grant_type": "authorization_code", "resource": RESOURCE, "code": code, "redirect_uri": REDIRECT,
                                     "client_id": client_id, "code_verifier": "x" * 50})
    assert wrong.status_code == 400
    _tokens(web, client_id, code, verifier)
    again = web.post("/token", data={"grant_type": "authorization_code", "resource": RESOURCE, "code": code, "redirect_uri": REDIRECT,
                                     "client_id": client_id, "code_verifier": verifier})
    assert again.status_code == 400
    assert web.get(approve_path).status_code == 410  # the approval page can't be reused either


def test_refresh_rotates_and_a_reused_refresh_token_ends_the_connection(web, org_id):
    client_id, tokens = _connect(web, org_id)
    refreshed = web.post("/token", data={"grant_type": "refresh_token", "resource": RESOURCE, "refresh_token": tokens["refresh_token"],
                                         "client_id": client_id})
    assert refreshed.status_code == 200
    new = refreshed.json()
    assert new["refresh_token"] != tokens["refresh_token"]
    assert "projects" in _result(_call(web, new["access_token"], "list_projects"))

    replay = web.post("/token", data={"grant_type": "refresh_token", "resource": RESOURCE, "refresh_token": tokens["refresh_token"],
                                      "client_id": client_id})
    assert replay.status_code == 400
    assert _call(web, new["access_token"], "list_projects").status_code == 401


def test_disconnecting_or_leaving_the_org_stops_the_assistant(web, pg_conn, org_id, test_user):
    _, first = _connect(web, org_id)
    grant = mcp_auth.list_grants(pg_conn, test_user["id"])[0]
    settings_page = web.get(f"/orgs/{org_id}/settings").text
    assert "Connected</span> <bdi>Test Assistant</bdi>" in settings_page and "Not connected" not in settings_page
    page = web.get("/account/assistants")
    assert "<h1>Claude access</h1>" in page.text and "Test Assistant" in page.text
    assert "Connected assistants" not in page.text
    web.post(f"/account/assistants/{grant['id']}/disconnect")
    assert _call(web, first["access_token"], "list_projects").status_code == 401
    assert "Not connected</span>" in web.get(f"/orgs/{org_id}/settings").text

    _, second = _connect(web, org_id)
    pg_conn.execute("DELETE FROM user_orgs WHERE user_id = %s AND org_id = %s", (test_user["id"], org_id))
    assert _call(web, second["access_token"], "list_projects").status_code == 401


def test_declining_sends_the_assistant_away_empty_handed(web, pg_conn):
    approve_path, _ = _start(web, _register(web))
    resp = web.post(approve_path, data={"decision": "deny"}, follow_redirects=False)
    assert "error=access_denied" in resp.headers["location"]
    assert pg_conn.execute("SELECT count(*) AS n FROM mcp_grants").fetchone()["n"] == 0


def test_approving_for_an_org_you_dont_belong_to_is_refused(web, pg_conn):
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()["id"])
    approve_path, _ = _start(web, _register(web))
    resp = web.post(approve_path, data={"decision": "approve", "org_id": other}, follow_redirects=False)
    assert resp.status_code == 410
    assert pg_conn.execute("SELECT count(*) AS n FROM mcp_grants").fetchone()["n"] == 0


@pytest.mark.parametrize("uri", ["http://evil.example/cb", "javascript:alert(1)", "https://user:pw@example.com/cb"])
def test_assistants_can_only_return_people_to_safe_addresses(web, uri):
    resp = web.post("/register", json={"redirect_uris": [uri], "client_name": "Bad", "token_endpoint_auth_method": "none"})
    assert resp.status_code == 400



@pytest.mark.parametrize('resource', [None, '', 'http://localhost:8000', 'http://localhost:8000/api',
                                    'https://other.example/mcp', RESOURCE+'?tenant=other', RESOURCE+'#mcp', RESOURCE.replace('localhost','local\thost')])
def test_authorization_requires_the_advertised_mcp_resource(web, pg_conn, resource):
    client_id = _register(web)
    _, challenge = _pkce()
    params = {'response_type':'code', 'client_id':client_id, 'redirect_uri':REDIRECT,
              'code_challenge':challenge, 'code_challenge_method':'S256'}
    if resource is not None:
        params['resource'] = resource
    response = web.get('/authorize', params=params, follow_redirects=False)
    assert response.status_code in (302, 400)
    assert 'invalid_target' in response.text or 'error=invalid_target' in response.headers.get('location', '')
    assert pg_conn.execute('SELECT count(*) AS n FROM mcp_auth_requests').fetchone()['n'] == 0


@pytest.mark.parametrize('resource', [None, '', 'https://other.example/mcp', RESOURCE+'?tenant=other'])
def test_wrong_token_resource_does_not_consume_the_code(web, org_id, resource):
    client_id = _register(web)
    path, verifier = _start(web, client_id)
    code = _approve(web, path, org_id)
    data = {'grant_type':'authorization_code', 'code':code, 'redirect_uri':REDIRECT,
            'client_id':client_id, 'code_verifier':verifier}
    if resource is not None:
        data['resource'] = resource
    denied = web.post('/token', data=data)
    assert denied.status_code == 400
    assert 'no-store' in {part.strip() for part in denied.headers['cache-control'].split(',')}
    tokens = _tokens(web, client_id, code, verifier)
    assert 'projects' in _result(_call(web, tokens['access_token'], 'list_projects'))


@pytest.mark.parametrize('resource', [None, '', 'https://other.example/mcp'])
def test_wrong_refresh_resource_does_not_consume_the_refresh_token(web, pg_conn, org_id, resource):
    client_id, tokens = _connect(web, org_id)
    data = {'grant_type':'refresh_token', 'refresh_token':tokens['refresh_token'], 'client_id':client_id}
    if resource is not None:
        data['resource'] = resource
    assert web.post('/token', data=data).status_code == 400
    response = web.post('/token', data={**data, 'resource':RESOURCE})
    assert response.status_code == 200
    refreshed = response.json()
    assert 'projects' in _result(_call(web, refreshed['access_token'], 'list_projects'))
    for token in (refreshed['access_token'], refreshed['refresh_token']):
        row = pg_conn.execute('SELECT params FROM mcp_tokens WHERE token_hash=%s', (mcp_auth._hash(token),)).fetchone()
        assert row['params']['resource'] == RESOURCE


@pytest.mark.parametrize('params', [{}, {'resource':RESOURCE}, {'resource':RESOURCE, 'scopes':[]},
                                   {'resource':RESOURCE,'scopes':['suggest']},
                                   {'resource':RESOURCE,'scopes':['read','admin']},
                                   {'resource':'https://other.example/api','scopes':['read']}])
def test_unbound_or_scopeless_access_tokens_never_inherit_the_grant(web, pg_conn, org_id, params):
    _, tokens = _connect(web, org_id)
    pg_conn.execute('UPDATE mcp_tokens SET params=%s::jsonb WHERE token_hash=%s',
                    (json.dumps(params), mcp_auth._hash(tokens['access_token'])))
    assert _call(web, tokens['access_token'], 'list_projects').status_code == 401


def test_refresh_downscope_survives_another_refresh_and_cannot_upgrade(web, pg_conn, org_id):
    client_id, tokens = _connect(web, org_id)
    response = web.post('/token', data={'grant_type':'refresh_token','refresh_token':tokens['refresh_token'],
                                     'client_id':client_id,'resource':RESOURCE,'scope':'read'})
    assert response.status_code == 200
    read_token = response.json()
    assert read_token['scope'] == 'read'
    upgrade = web.post('/token', data={'grant_type':'refresh_token','refresh_token':read_token['refresh_token'],
                                     'client_id':client_id,'resource':RESOURCE,'scope':'read suggest'})
    assert upgrade.status_code == 400 and upgrade.json()['error'] == 'invalid_scope'
    response = web.post('/token', data={'grant_type':'refresh_token','refresh_token':read_token['refresh_token'],
                                     'client_id':client_id,'resource':RESOURCE})
    assert response.status_code == 200 and response.json()['scope'] == 'read'
    refreshed = response.json()
    assert 'read only' in _result(_call(web, refreshed['access_token'], 'add_signal', {'text':'x'}))['error']
    assert 'projects' in _result(_call(web, refreshed['access_token'], 'list_projects'))


def test_removed_scope_expiry_and_opaque_unknown_tokens_are_refused(web, pg_conn, org_id):
    _, tokens = _connect(web, org_id)
    pg_conn.execute("UPDATE mcp_tokens SET expires_at=now()-interval '1 minute' WHERE token_hash=%s",
                    (mcp_auth._hash(tokens['access_token']),))
    assert _call(web, tokens['access_token'], 'list_projects').status_code == 401
    assert _call(web, 'token-from-a-different-api', 'list_projects').status_code == 401
    _, tokens = _connect(web, org_id)
    pg_conn.execute("UPDATE mcp_grants SET scopes=ARRAY['read'] WHERE id=(SELECT grant_id FROM mcp_tokens WHERE token_hash=%s)",
                    (mcp_auth._hash(tokens['access_token']),))
    assert _call(web, tokens['access_token'], 'list_projects').status_code == 401


def test_a_token_cannot_select_another_tenant(web, pg_conn, org_id):
    _, tokens = _connect(web, org_id)
    other = str(pg_conn.execute("INSERT INTO orgs(name,is_pilot) VALUES ('Other MCP tenant',true) RETURNING id").fetchone()['id'])
    project = str(pg_conn.execute("INSERT INTO projects(org_id,project_name,status) VALUES (%s,'Hidden MCP project','finalized') RETURNING id", (other,)).fetchone()['id'])
    response = _result(_call(web, tokens['access_token'], 'get_project_status', {'project':project}))
    assert 'error' in response and 'Hidden MCP project' not in json.dumps(response)
    assert 'Hidden MCP project' not in json.dumps(_result(_call(web, tokens['access_token'], 'list_projects')))


def test_refresh_for_a_revoked_grant_or_removed_member_fails(web, pg_conn, org_id, test_user):
    client_id, tokens = _connect(web, org_id)
    grant = mcp_auth.list_grants(pg_conn, test_user['id'])[0]
    mcp_auth.revoke_grant(pg_conn, grant['id'])
    assert web.post('/token', data={'grant_type':'refresh_token','refresh_token':tokens['refresh_token'],
                                  'client_id':client_id,'resource':RESOURCE}).status_code == 400
    client_id, tokens = _connect(web, org_id)
    pg_conn.execute('DELETE FROM user_orgs WHERE org_id=%s AND user_id=%s', (org_id,test_user['id']))
    assert web.post('/token', data={'grant_type':'refresh_token','refresh_token':tokens['refresh_token'],
                                  'client_id':client_id,'resource':RESOURCE}).status_code == 400


@pytest.mark.parametrize('resource', [None, 'https://other.example/mcp'])
def test_sdk_checks_audience_even_if_a_verifier_returns_the_wrong_one(web, monkeypatch, resource):
    import time
    verified = []
    async def wrong_token(token):
        verified.append(token)
        return mcp_auth.AccessGrantToken(token=token, client_id='test', scopes=['read'],
             expires_at=int(time.time())+3600, resource=resource, subject='test',
             claims={'org_id':'test'}, grant_id='test')
    monkeypatch.setattr(main.mcp_http.provider, 'load_access_token', wrong_token)
    assert _call(web, 'any-token', 'list_projects').status_code == 401
    assert verified == ['any-token']


@pytest.mark.parametrize('params', [{'resource':RESOURCE}, {'resource':RESOURCE,'scopes':[]},
                                   {'resource':None,'scopes':['read']}])
def test_unbound_or_scopeless_refresh_tokens_require_reconnection(web, pg_conn, org_id, params):
    client_id, tokens = _connect(web, org_id)
    pg_conn.execute('UPDATE mcp_tokens SET params=%s::jsonb WHERE token_hash=%s',
                    (json.dumps(params),mcp_auth._hash(tokens['refresh_token'])))
    response = web.post('/token', data={'grant_type':'refresh_token','refresh_token':tokens['refresh_token'],
                                     'client_id':client_id,'resource':RESOURCE})
    assert response.status_code == 400 and response.json()['error'] == 'invalid_grant'


def test_token_request_rejects_duplicate_resources_and_oversized_forms(web):
    from urllib.parse import urlencode
    headers = {'Content-Type':'application/x-www-form-urlencoded'}
    response = web.post('/token', headers=headers, content=urlencode([('resource',RESOURCE),('resource',RESOURCE)]))
    assert response.status_code == 400 and response.json()['error'] == 'invalid_target'
    response = web.post('/token', headers=headers, content=urlencode({'resource':RESOURCE,'padding':'x'*16384}))
    assert response.status_code == 413
    assert 'no-store' in {part.strip() for part in response.headers['cache-control'].split(',')}


@pytest.mark.parametrize('invalidate', ['revoke', 'remove_member'])
def test_exchange_rechecks_a_grant_after_the_sdk_loaded_the_refresh(web, pg_conn, org_id, test_user, invalidate):
    import asyncio
    from mcp.server.auth.provider import TokenError
    client_id, tokens = _connect(web, org_id)
    provider = main.mcp_http.provider
    client = asyncio.run(provider.get_client(client_id))
    loaded = asyncio.run(provider.load_refresh_token(client, tokens['refresh_token']))
    assert loaded is not None
    if invalidate == 'revoke':
        mcp_auth.revoke_grant(pg_conn, loaded.grant_id)
    else:
        pg_conn.execute('DELETE FROM user_orgs WHERE org_id=%s AND user_id=%s', (org_id,test_user['id']))
    count = pg_conn.execute('SELECT count(*) AS n FROM mcp_tokens').fetchone()['n']
    with pytest.raises(TokenError):
        asyncio.run(provider.exchange_refresh_token(client, loaded, ['read']))
    assert pg_conn.execute('SELECT count(*) AS n FROM mcp_tokens').fetchone()['n'] == count


def test_suggest_is_ticked_to_start_and_unticking_it_grants_reading_only(web, org_id):
    """Claude sets up the project and saves updates, so Suggest starts ticked; it is still the person's choice."""
    import re
    approve_path, _ = _start(web, _register(web))
    page = web.get(approve_path).text
    box = re.search(r'<input type="checkbox" name="suggest"[^>]*>', page).group(0)
    assert "checked" in box and "Leave it off to start" not in page

    _, tokens = _connect(web, org_id, suggest=False)  # what unticking the box posts
    assert tokens["scope"] == "read"


def test_text_only_client_reads_project_status_and_rechecks_source_and_grant_access(web, pg_conn, org_id, test_user):
    """A real HTTP MCP exchange with no Apps capability still gets authorized JSON text."""
    from jsonschema import Draft202012Validator
    from pmo_agents.mcp_payloads import decoded_schema

    project = str(pg_conn.execute(
        "INSERT INTO projects(org_id, project_name, status) VALUES (%s, 'Text-only launch', 'finalized') RETURNING id",
        (org_id,)).fetchone()['id'])
    source = str(pg_conn.execute(
        "INSERT INTO inbox_messages(org_id, source, body, is_personal, owner_user_id) "
        "VALUES (%s, 'chat', 'TEXT_FALLBACK_PRIVATE_CANARY', true, %s) RETURNING id",
        (org_id, test_user['id'])).fetchone()['id'])
    pg_conn.execute(
        "INSERT INTO risk_register(project_id, risk_key, risk_description, severity, evidence) "
        "VALUES (%s, 'text-client-risk', 'TEXT_FALLBACK_PRIVATE_CANARY', 'high', %s::jsonb)",
        (project, json.dumps([{'message_id': source}])))
    _, tokens = _connect(web, org_id, suggest=False)
    token = tokens['access_token']
    listed = _result(_call(web, token, 'list_projects'))
    assert listed['projects'][0]['project_id'] == project
    assert listed['projects'][0]['open_risks'] == 1
    response = _call(web, token, 'get_project_status', {'project': project})
    content = response.json()['result']['content']
    assert len(content) == 1 and content[0]['type'] == 'text'
    body = _result(response)
    Draft202012Validator(decoded_schema('get_project_status')).validate(body)
    assert body['risk_count'] == 1 and 'TEXT_FALLBACK_PRIVATE_CANARY' in content[0]['text']
    assert body['web_path'] == f'/orgs/{org_id}/projects/{project}'

    pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s", (source,))
    after = _result(_call(web, token, 'get_project_status', {'project': project}))
    assert after['risk_count'] == 0 and after['open_risks'] == []
    assert 'TEXT_FALLBACK_PRIVATE_CANARY' not in json.dumps(after)
    assert _result(_call(web, token, 'list_projects'))['projects'][0]['open_risks'] == 0
    assert 'read only' in _result(_call(web, token, 'add_signal', {'text': 'Must be refused'}))['error']

    grant = mcp_auth.list_grants(pg_conn, test_user['id'])[0]
    mcp_auth.revoke_grant(pg_conn, grant['id'])
    assert _call(web, token, 'get_project_status', {'project': project}).status_code == 401


@pytest.mark.parametrize('approve_upgrade', [False, True])
def test_suggestion_upgrade_requires_fresh_consent_and_keeps_existing_reads(web, pg_conn, org_id, approve_upgrade):
    client_id, original = _connect(web, org_id, suggest=False)
    old_token = original['access_token']
    approve_path, verifier = _start(web, client_id, scope='read suggest')
    page = web.get(approve_path)
    assert 'name="suggest"' in page.text
    # Opening re-consent has not upgraded the existing connection.
    assert 'read only' in _result(_call(web, old_token, 'add_signal', {'text': 'Before consent'}))['error']
    if approve_upgrade:
        code = _approve(web, approve_path, org_id, suggest=True)
        upgraded = _tokens(web, client_id, code, verifier)
        assert upgraded['scope'] == 'read suggest'
        assert _result(_call(web, upgraded['access_token'], 'add_signal', {'text': 'Explicitly consented update'}))['added']
    else:
        denied = web.post(approve_path, data={'decision': 'deny'}, follow_redirects=False)
        assert 'error=access_denied' in denied.headers['location']
        assert pg_conn.execute('SELECT count(*) n FROM mcp_grants').fetchone()['n'] == 1
    # Re-consent creates a new constrained grant; it never widens an already issued token.
    assert 'projects' in _result(_call(web, old_token, 'list_projects'))
    assert 'read only' in _result(_call(web, old_token, 'add_signal', {'text': 'Old token stays read-only'}))['error']


# --- MCP-12: a self-chosen client name can't disguise where the person will be sent -------------------------------

@pytest.mark.parametrize("name", [
    "Claude\u202e",                                      # right-to-left override: would reverse the host printed after it
    "Claude\u2066x\u2069",                               # isolate controls
    "Clau\u200bde",                                      # zero-width space
    "Claude\nIt will send you back to claude.ai",        # a line break to fake the sentence that names the host
    "Claude\u2028claude.ai",                             # line separator
])
def test_registration_refuses_client_names_with_hidden_or_layout_characters(web, pg_conn, name):
    resp = web.post("/register", json={"redirect_uris": [REDIRECT], "client_name": name, "token_endpoint_auth_method": "none"})
    assert resp.status_code == 400 and "client_name" in resp.text
    assert pg_conn.execute("SELECT count(*) AS n FROM mcp_clients").fetchone()["n"] == 0


def test_an_older_client_name_with_hidden_characters_is_cleaned_and_isolated_on_the_approval_page(web, pg_conn):
    client_id = _register(web)
    pg_conn.execute("UPDATE mcp_clients SET client_info = jsonb_set(client_info, '{client_name}', to_jsonb(%s::text)) "
                    "WHERE client_id = %s", ("Claude\u202e\nreal <b>", client_id))
    approve_path, _ = _start(web, client_id)
    page = web.get(approve_path).text
    assert "\u202e" not in page and "Claude\nreal" not in page
    assert "<bdi>Claudereal &lt;b&gt;</bdi>" in page
    assert '<bdi dir="ltr">localhost</bdi>' in page or '<bdi dir="ltr">127.0.0.1</bdi>' in page


def test_look_alike_hosts_are_shown_in_their_encoded_form(web):
    resp = web.post("/register", json={"redirect_uris": ["https://cl\u0430ude.ai/cb"], "client_name": "Claude",
                                       "token_endpoint_auth_method": "none"})
    assert resp.status_code == 201
    stored = resp.json()["redirect_uris"][0]
    assert stored.startswith("https://xn--")             # the approval page prints this host, not "claude.ai"


def test_display_client_name_falls_back_when_nothing_printable_is_left():
    from pmo_agents.mcp_auth import UNNAMED_CLIENT, display_client_name
    assert display_client_name("\u202e\u200b\n") == UNNAMED_CLIENT
    assert display_client_name(None) == UNNAMED_CLIENT
    assert display_client_name("x" * 150) == "x" * 100


def test_the_activity_list_shows_cleaned_client_names(web, pg_conn, org_id):
    from pmo_agents import mcp_audit
    client_id, tokens = _connect(web, org_id)
    _result(_call(web, tokens["access_token"], "list_projects"))
    pg_conn.execute("UPDATE mcp_clients SET client_info = jsonb_set(client_info, '{client_name}', to_jsonb(%s::text)) "
                    "WHERE client_id = %s", ("Test\u202e Assistant", client_id))
    names = {e["assistant"] for e in mcp_audit.list_events(pg_conn, org_id=org_id)}
    assert names == {"Test Assistant"}


def test_the_decide_permission_is_offered_only_when_switched_on_and_only_if_ticked(web, org_id, monkeypatch):
    import re
    from pmo_agents.config import settings
    # Off for the deployment: no box, and a posted tick is trimmed away.
    monkeypatch.setattr(settings, "mcp_decide_enabled", False)
    path, verifier = _start(web, (client := _register(web)))
    assert 'name="decide"' not in web.get(path).text
    resp = web.post(path, data={"decision": "approve", "org_id": org_id, "suggest": "yes", "decide": "yes"}, follow_redirects=False)
    code = parse_qs(urlsplit(resp.headers["location"]).query)["code"][0]
    assert "decide" not in _tokens(web, client, code, verifier)["scope"].split()
    # On: the box is there but unticked; a plain Connect never grants it; ticking it does.
    monkeypatch.setattr(settings, "mcp_decide_enabled", True)
    path, verifier = _start(web, (client := _register(web)))
    box = re.search(r'<input type="checkbox" name="decide"[^>]*>', web.get(path).text).group(0)
    assert "checked" not in box
    resp = web.post(path, data={"decision": "approve", "org_id": org_id, "suggest": "yes"}, follow_redirects=False)
    code = parse_qs(urlsplit(resp.headers["location"]).query)["code"][0]
    assert "decide" not in _tokens(web, client, code, verifier)["scope"].split()
    path, verifier = _start(web, (client := _register(web)))
    resp = web.post(path, data={"decision": "approve", "org_id": org_id, "suggest": "yes", "decide": "yes"}, follow_redirects=False)
    code = parse_qs(urlsplit(resp.headers["location"]).query)["code"][0]
    assert "decide" in _tokens(web, client, code, verifier)["scope"].split()
