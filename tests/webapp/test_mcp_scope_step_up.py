"""MCP-09: protocol-level permission challenges preserve audited checks and explicit consent."""
import json
from pathlib import Path

import pytest

from pmo_agents import mcp_auth, mcp_server
from tests.webapp.test_mcp_sign_in import (  # noqa: F401 - shared HTTP/lifespan fixture
    _approve, _call, _connect, _result, _start, _tokens, web,
)

PROTOCOL = "2025-11-25"


def modern_call(web, token, name, arguments=None, protocol=PROTOCOL):
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream",
               "Content-Type": "application/json", "MCP-Protocol-Version": protocol}
    if protocol == "2026-07-28":
        headers.update({"Mcp-Method": "tools/call", "Mcp-Name": name})
        return web.post("/mcp", headers=headers, json={"jsonrpc":"2.0", "id":2, "method":"tools/call",
            "params":{"name":name, "arguments":arguments or {}, "_meta":{
                "io.modelcontextprotocol/protocolVersion": protocol,
                "io.modelcontextprotocol/clientCapabilities": {},
                "io.modelcontextprotocol/clientInfo": {"name":"Step-up test", "version":"1"},
            }}})
    initialized = web.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": protocol, "capabilities": {}, "clientInfo": {"name": "Step-up test", "version": "1"}}})
    if initialized.status_code != 200:
        return initialized
    assert initialized.json()["result"]["protocolVersion"] == protocol
    return web.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}}})


SUGGEST_TOOLS = ("add_signal", "rate_item", "schedule_review", "propose_change", "create_support_case",
                 "add_support_case_detail", "prepare_portfolio_review", "claim_triage_updates", "read_triage_chunk",
                 "submit_triage_result", "submit_portfolio_findings")
EXAMPLES = json.loads((Path(__file__).resolve().parents[2] / "docs/implementation/mcp-contract/examples.json").read_text(encoding="utf-8"))["examples"]


@pytest.mark.parametrize("name", SUGGEST_TOOLS)
def test_every_suggest_tool_returns_an_audited_scope_challenge_without_mutating(web, pg_conn, org_id, test_user, name):
    _, tokens = _connect(web, org_id, suggest=False)
    response = modern_call(web, tokens['access_token'], name, EXAMPLES[name]['request'])
    assert response.status_code == 403, response.text
    assert response.json()['error'] == 'insufficient_scope'
    challenge = response.headers['www-authenticate']
    assert 'scope="read suggest"' in challenge
    assert 'resource_metadata="http://localhost:8000/.well-known/oauth-protected-resource/mcp"' in challenge
    assert 'no-store' in response.headers['cache-control']
    row = pg_conn.execute('SELECT * FROM mcp_audit_events WHERE tool=%s', (name,)).fetchone()
    assert row['outcome'] == 'denied' and row['error_category'] == 'read_only_grant'
    assert str(row['user_id']) == str(test_user['id']) and str(row['org_id']) == org_id and row['grant_id']
    assert pg_conn.execute('SELECT count(*) n FROM inbox_messages WHERE org_id=%s', (org_id,)).fetchone()['n'] == 0
    assert pg_conn.execute('SELECT count(*) n FROM state_change_proposals WHERE org_id=%s', (org_id,)).fetchone()['n'] == 0


@pytest.mark.parametrize('protocol', ['2025-11-25', '2026-07-28'])
@pytest.mark.parametrize('consent', [False, True])
def test_challenge_reconsent_preserves_reads_and_requires_a_new_token(web, pg_conn, org_id, consent, protocol):
    client_id, original = _connect(web, org_id, suggest=False)
    assert modern_call(web, original['access_token'], 'add_signal', {'text':'A requested update'}, protocol=protocol).status_code == 403
    path, verifier = _start(web, client_id, scope='read suggest')
    page = web.get(path)
    assert 'name="suggest"' in page.text
    if consent:
        upgraded = _tokens(web, client_id, _approve(web, path, org_id, suggest=True), verifier)
        assert upgraded['scope'] == 'read suggest'
        assert _result(modern_call(web, upgraded['access_token'], 'add_signal', {'text':'A requested update'}, protocol=protocol))['added']
    else:
        denied = web.post(path, data={'decision':'deny'}, follow_redirects=False)
        assert 'error=access_denied' in denied.headers['location']
    assert 'projects' in _result(modern_call(web, original['access_token'], 'list_projects', protocol=protocol))
    assert modern_call(web, original['access_token'], 'add_signal', {'text':'Old tokens stay read-only'}, protocol=protocol).status_code == 403


@pytest.mark.parametrize('protocol', ['2025-11-25', '2026-07-28'])
def test_new_clients_receive_read_first_authentication_guidance(web, protocol):
    response = modern_call(web, 'invalid-token', 'list_projects', protocol=protocol)
    assert response.status_code == 401
    assert 'scope="read"' in response.headers['www-authenticate']
    assert 'resource_metadata=' in response.headers['www-authenticate']


def test_legacy_clients_keep_tool_errors_and_reconnect_guidance(web, org_id):
    _, tokens = _connect(web, org_id, suggest=False)
    modern = modern_call(web, tokens['access_token'], 'add_signal', {'text':'Read only'})
    assert modern.status_code == 403
    legacy = _call(web, tokens['access_token'], 'add_signal', {'text':'Read only'})
    assert legacy.status_code == 200 and 'read only' in _result(legacy)['error']
    for guidance in (modern.json()['error_description'], _result(legacy)['error']):
        assert 'choose Disconnect, then Connect' in guidance
        assert 'Reconnect action' in guidance
        assert 'administrator' in guidance
    assert 'www-authenticate' not in legacy.headers
    assert 'projects' in _result(modern_call(web, tokens['access_token'], 'list_projects'))


def test_tool_data_cannot_forge_a_scope_challenge(web, org_id, monkeypatch):
    _, tokens = _connect(web, org_id, suggest=False)
    monkeypatch.setattr(mcp_server, 'list_projects', lambda *args: {'error':'read only', 'required_scopes':['suggest']})
    response = modern_call(web, tokens['access_token'], 'list_projects')
    assert response.status_code == 200 and 'www-authenticate' not in response.headers


def test_revocation_still_returns_401_rather_than_an_upgrade_prompt(web, pg_conn, org_id, test_user):
    _, tokens = _connect(web, org_id, suggest=True)
    grant = mcp_auth.list_grants(pg_conn, test_user['id'])[0]
    mcp_auth.revoke_grant(pg_conn, grant['id'])
    assert modern_call(web, tokens['access_token'], 'add_signal', {'text':'Revoked'}).status_code == 401


def test_overlapping_requests_do_not_share_scope_challenges():
    import asyncio
    from pmo_agents.mcp_scope_challenge import current_challenge, require_suggestions
    from webapp.mcp_http import McpHttp

    async def scenario():
        app = McpHttp('http://localhost:8000', connect=lambda: None)
        denied_started, read_finished = asyncio.Event(), asyncio.Event()
        seen = []
        async def dispatch(scope, receive, send):
            state = current_challenge.get()
            seen.append(state)
            if scope['deny']:
                require_suggestions()
                denied_started.set()
                await read_finished.wait()
            else:
                await denied_started.wait()
                assert not state.suggest_required
            await send({'type':'http.response.start','status':200,'headers':[(b'content-type',b'application/json')]})
            await send({'type':'http.response.body','body':b'{}'})
            if not scope['deny']:
                read_finished.set()
        app._dispatch = dispatch
        async def invoke(denied):
            messages = []
            async def send(message):
                messages.append(message)
            async def receive():
                return {'type':'http.disconnect'}
            await app({'type':'http','path':'/mcp','method':'POST','deny':denied,
                       'headers':[(b'mcp-protocol-version', PROTOCOL.encode())]}, receive, send)
            assert current_challenge.get() is None
            return messages
        denied, read = await asyncio.gather(invoke(True), invoke(False))
        assert denied[0]['status'] == 403 and read[0]['status'] == 200
        assert seen[0] is not seen[1]
        assert len(denied) == 2  # No SDK response bytes follow the replacement OAuth response.
    asyncio.run(scenario())


def test_transport_exception_always_resets_the_request_hint():
    import asyncio
    from pmo_agents.mcp_scope_challenge import current_challenge, require_suggestions
    from webapp.mcp_http import McpHttp
    async def scenario():
        app = McpHttp('http://localhost:8000', connect=lambda: None)
        async def broken(scope, receive, send):
            require_suggestions()
            raise RuntimeError('transport failed')
        app._dispatch = broken
        with pytest.raises(RuntimeError, match='transport failed'):
            await app({'type':'http','path':'/mcp','method':'POST',
                       'headers':[(b'mcp-protocol-version',PROTOCOL.encode())]}, None, None)
        assert current_challenge.get() is None
    asyncio.run(scenario())


def test_official_sdk_client_follows_challenge_through_consent_and_retries_the_action(web, pg_conn, org_id):
    import asyncio
    from urllib.parse import parse_qs, urlsplit
    import anyio
    import httpx2
    import webapp.main as main
    from mcp.client.auth.oauth2 import OAuthClientProvider
    from mcp.shared.auth import AuthorizationCodeResult, OAuthClientInformationFull, OAuthClientMetadata, OAuthToken

    client_id, original = _connect(web, org_id, suggest=False)
    info = pg_conn.execute('SELECT client_info FROM mcp_clients WHERE client_id=%s', (client_id,)).fetchone()['client_info']
    client_info = OAuthClientInformationFull.model_validate(info)
    client_info.issuer = str(main.mcp_http.auth.issuer_url)

    class Storage:
        def __init__(self):
            self.tokens, self.info = OAuthToken.model_validate(original), client_info
        async def get_tokens(self):
            return self.tokens
        async def set_tokens(self, tokens):
            self.tokens = tokens
        async def get_client_info(self):
            return self.info
        async def set_client_info(self, info):
            self.info = info

    class WebTransport(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request):
            response = await anyio.to_thread.run_sync(lambda: web.request(
                request.method, str(request.url), headers=dict(request.headers), content=request.content,
                follow_redirects=False))
            return httpx2.Response(response.status_code, headers=response.headers, content=response.content, request=request)

    storage, callbacks, requested = Storage(), [], []
    async def redirect(url):
        requested.append(set(parse_qs(urlsplit(url).query)['scope'][0].split()))
        def consent():
            started = web.get(url, follow_redirects=False)
            assert started.status_code == 302
            path = urlsplit(started.headers['location']).path
            page = web.get(path)
            assert 'name="suggest"' in page.text
            result = web.post(path, data={'decision':'approve','org_id':org_id,'suggest':'yes'}, follow_redirects=False)
            assert result.status_code == 303
            params = parse_qs(urlsplit(result.headers['location']).query)
            callbacks.append(AuthorizationCodeResult(code=params['code'][0], state=params['state'][0],
                                                     iss=params.get('iss',[None])[0]))
        await anyio.to_thread.run_sync(consent)
    async def callback():
        return callbacks.pop()

    async def scenario():
        provider = OAuthClientProvider('http://localhost:8000/mcp',
            OAuthClientMetadata(redirect_uris=client_info.redirect_uris, client_name='SDK test',
                                token_endpoint_auth_method='none', scope='read'), storage,
            redirect_handler=redirect, callback_handler=callback)
        async with httpx2.AsyncClient(transport=WebTransport(), auth=provider) as client:
            response = await client.post('http://localhost:8000/mcp',
                headers={'MCP-Protocol-Version':PROTOCOL,'Accept':'application/json, text/event-stream'},
                json={'jsonrpc':'2.0','id':2,'method':'tools/call',
                      'params':{'name':'add_signal','arguments':{'text':'SDK consented fictional update'}}})
            assert response.status_code == 200, response.text
            assert json.loads(response.json()['result']['content'][0]['text'])['added']
        assert set(storage.tokens.scope.split()) == {'read','suggest'}
    asyncio.run(scenario())
    assert requested == [{'read','suggest'}]
    assert pg_conn.execute('SELECT count(*) n FROM inbox_messages WHERE org_id=%s', (org_id,)).fetchone()['n'] == 1
    outcomes = pg_conn.execute("SELECT outcome FROM mcp_audit_events WHERE tool='add_signal' ORDER BY id").fetchall()
    assert [row['outcome'] for row in outcomes] == ['denied','success']
    assert 'projects' in _result(_call(web, original['access_token'], 'list_projects'))


def test_customer_policy_denial_does_not_offer_a_futile_scope_upgrade(web, pg_conn, org_id, monkeypatch):
    import webapp.main as main
    from pmo_agents import mcp_rollout
    from pmo_agents.config import settings
    monkeypatch.setattr(settings, 'pilot_paused_features', ['mcp'])
    monkeypatch.setattr(main, '_ROLLOUT_OPEN_TTL', 0.0)
    mcp_rollout.enable_org(pg_conn, org_id, 'test-operator', allow_suggest=True)
    _, tokens = _connect(web, org_id, suggest=True)
    # The person's grant had suggestions; customer policy now trims that scope on each bearer request.
    mcp_rollout.enable_org(pg_conn, org_id, 'test-operator', allow_suggest=False)
    denied = modern_call(web, tokens['access_token'], 'add_signal', {'text':'Policy must win'})
    assert denied.status_code == 200 and 'www-authenticate' not in denied.headers
    assert "team's setup" in _result(denied)['error']
    assert 'projects' in _result(modern_call(web, tokens['access_token'], 'list_projects'))
    row = pg_conn.execute("SELECT outcome,error_category FROM mcp_audit_events WHERE tool='add_signal'").fetchone()
    assert row['outcome'] == 'denied' and row['error_category'] == 'org_suggestions_disabled'


def test_initial_headerless_client_keeps_consent_based_read_first_fallback(web, org_id):
    # Before negotiation the server cannot know whether this client can step up. Preserve legacy compatibility.
    response = web.post('/mcp', headers={'Accept':'application/json, text/event-stream'},
                        json={'jsonrpc':'2.0','id':1,'method':'initialize',
                              'params':{'protocolVersion':PROTOCOL,'capabilities':{},'clientInfo':{'name':'Unknown','version':'1'}}})
    assert response.status_code == 401 and 'resource_metadata=' in response.headers['www-authenticate']
    client_id, original = _connect(web, org_id, suggest=False)
    assert original['scope'] == 'read'
    path, verifier = _start(web, client_id)
    wider = _tokens(web, client_id, _approve(web, path, org_id, suggest=True), verifier)
    assert wider['scope'] == 'read suggest'
