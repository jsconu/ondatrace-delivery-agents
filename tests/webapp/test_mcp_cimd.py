"""CIMD public identity -> normal consent/PKCE/scopes, alongside existing DCR clients."""
import json

import pytest

from pmo_agents import mcp_cimd, mcp_auth
from pmo_agents.config import settings
from tests.webapp.test_mcp_sign_in import (REDIRECT, RESOURCE, _approve, _call, _connect, _pkce,
                                         _result, _start, _tokens, web)  # noqa: F401

URL = "https://assistant.example/client.json"


@pytest.fixture
def metadata(monkeypatch):
    monkeypatch.setattr(settings, "mcp_cimd_enabled", True)
    state = {"document": {"client_id": URL, "client_name": "CIMD assistant", "redirect_uris": [REDIRECT],
                          "token_endpoint_auth_method": "none"}, "calls": [], "cache": "max-age=60"}
    def download(url):
        state["calls"].append(url)
        if state.get('fail'):
            raise mcp_cimd.CimdError('fetch_failed')
        return json.dumps(state['document']).encode(), {"cache-control": state['cache']}
    monkeypatch.setattr(mcp_cimd, "_download", download)
    return state


def test_discovery_is_gated_and_legacy_registration_stays_available(web, monkeypatch):
    for enabled in (False, True):
        monkeypatch.setattr(settings, 'mcp_cimd_enabled', enabled)
        response = web.get('/.well-known/oauth-authorization-server')
        assert response.json()['client_id_metadata_document_supported'] is enabled
        assert response.json()['registration_endpoint'].endswith('/register')
        assert response.headers['access-control-allow-origin'] == '*'
        assert 'no-store' in response.headers['cache-control']


def test_cimd_consent_pkce_read_first_refresh_and_revoke(web, pg_conn, org_id, test_user, metadata):
    path, verifier = _start(web, URL, scope='read suggest')
    page = web.get(path)
    assert 'assistant.example' in page.text and 'not an Ondatrace endorsement' in page.text
    assert 'return address is on your computer' in page.text
    tokens = _tokens(web, URL, _approve(web, path, org_id, suggest=False), verifier)
    assert tokens['scope'] == 'read'
    assert 'projects' in _result(_call(web, tokens['access_token'], 'list_projects'))
    assert 'read only' in _result(_call(web, tokens['access_token'], 'add_signal', {'text': 'must not save'}))['error']
    refreshed = web.post('/token', data={'grant_type':'refresh_token', 'resource':RESOURCE, 'client_id':URL,
                                       'refresh_token':tokens['refresh_token']})
    assert refreshed.status_code == 200 and refreshed.json()['scope'] == 'read'
    grant = mcp_auth.list_grants(pg_conn, test_user['id'])[0]
    web.post(f"/account/assistants/{grant['id']}/disconnect")
    assert _call(web, refreshed.json()['access_token'], 'list_projects').status_code == 401
    assert metadata['calls'] == [URL]  # Shared public metadata cache; consent was never cached.


def test_cimd_can_suggest_only_after_fresh_consent_and_dcr_still_works(web, org_id, metadata):
    path, verifier = _start(web, URL)
    tokens = _tokens(web, URL, _approve(web, path, org_id, suggest=True), verifier)
    assert _result(_call(web, tokens['access_token'], 'add_signal', {'text':'Explicitly allowed'}))['added']
    _, legacy = _connect(web, org_id, suggest=False)
    assert 'projects' in _result(_call(web, legacy['access_token'], 'list_projects'))


def test_expired_metadata_cannot_fall_back_to_old_registration(web, pg_conn, metadata):
    _start(web, URL)
    pg_conn.execute("UPDATE mcp_clients SET client_info = jsonb_set(client_info, '{cimd_cache_until}', '0') WHERE client_id=%s", (URL,))
    metadata['fail'] = True
    _, challenge = _pkce()
    response = web.get('/authorize', params={'client_id':URL, 'redirect_uri':REDIRECT, 'response_type':'code',
        'code_challenge':challenge, 'resource':RESOURCE}, follow_redirects=False)
    assert response.status_code == 400 and 'location' not in response.headers


@pytest.mark.parametrize('method', ['GET', 'POST'])
def test_redirects_are_literal_not_url_normalized(web, metadata, method):
    _, challenge = _pkce()
    params = {'client_id':URL, 'redirect_uri':'http://LOCALHOST:5555/callback', 'response_type':'code',
              'code_challenge':challenge, 'resource':RESOURCE}
    response = (web.get('/authorize', params=params, follow_redirects=False) if method == 'GET'
                else web.post('/authorize', data=params, follow_redirects=False))
    assert response.status_code == 400 and 'location' not in response.headers


def test_no_store_metadata_is_refetched_and_rejected_documents_are_not_cached(web, pg_conn, metadata):
    metadata['document']['client_id'] = URL + 'wrong'
    _, challenge = _pkce()
    params = {'client_id':URL, 'redirect_uri':REDIRECT, 'response_type':'code', 'code_challenge':challenge, 'resource':RESOURCE}
    assert web.get('/authorize', params=params).status_code == 400
    assert pg_conn.execute('SELECT 1 FROM mcp_clients WHERE client_id=%s', (URL,)).fetchone() is None
    metadata['document']['client_id'], metadata['cache'] = URL, 'no-store'
    _start(web, URL)
    before = len(metadata['calls'])
    _start(web, URL)
    assert len(metadata['calls']) > before


def test_disabled_cimd_never_fetches_a_url_but_existing_bearer_tokens_work(web, org_id, metadata, monkeypatch):
    path, verifier = _start(web, URL)
    tokens = _tokens(web, URL, _approve(web, path, org_id, suggest=False), verifier)
    before = len(metadata['calls'])
    monkeypatch.setattr(settings, 'mcp_cimd_enabled', False)
    assert 'projects' in _result(_call(web, tokens['access_token'], 'list_projects'))
    _, challenge = _pkce()
    assert web.get('/authorize', params={'client_id':URL, 'redirect_uri':REDIRECT, 'response_type':'code',
        'code_challenge':challenge, 'resource':RESOURCE}, follow_redirects=False).status_code == 400
    assert len(metadata['calls']) == before


def test_bad_pkce_cannot_consume_cimd_authorization(web, org_id, metadata):
    path, verifier = _start(web, URL)
    code = _approve(web, path, org_id)
    refused = web.post('/token', data={'grant_type':'authorization_code', 'resource':RESOURCE, 'client_id':URL,
        'code':code, 'redirect_uri':REDIRECT, 'code_verifier':'wrong'})
    assert refused.status_code == 400
    assert _tokens(web, URL, code, verifier)['access_token']


def test_malformed_metadata_callback_is_a_controlled_refusal_not_a_server_error(web, metadata):
    metadata['document']['redirect_uris'] = ['https://[']
    _, challenge = _pkce()
    response = web.get('/authorize', params={'client_id':URL, 'redirect_uri':REDIRECT,
        'response_type':'code', 'code_challenge':challenge, 'resource':RESOURCE}, follow_redirects=False)
    assert response.status_code == 400 and response.json()['error'] == 'invalid_client'


@pytest.mark.parametrize('change_metadata', [False, True])
def test_code_is_bound_to_original_literal_callback_even_when_urls_normalize_equally(web, pg_conn, org_id, metadata, change_metadata):
    alias = 'http://localhost:5555/a/../callback'
    metadata['document']['redirect_uris'] = [REDIRECT, alias]
    path, verifier = _start(web, URL)
    code = _approve(web, path, org_id)
    if change_metadata:
        metadata['document']['redirect_uris'] = [alias]
        pg_conn.execute("UPDATE mcp_clients SET client_info=jsonb_set(client_info,'{cimd_cache_until}','0') WHERE client_id=%s", (URL,))
    response = web.post('/token', data={'grant_type':'authorization_code', 'client_id':URL, 'resource':RESOURCE,
        'code':code, 'code_verifier':verifier, 'redirect_uri':alias})
    assert response.status_code == 400 and response.json()['error'] == 'invalid_grant'
    if change_metadata:
        metadata['document']['redirect_uris'] = [REDIRECT, alias]
        pg_conn.execute("UPDATE mcp_clients SET client_info=jsonb_set(client_info,'{cimd_cache_until}','0') WHERE client_id=%s", (URL,))
    assert _tokens(web, URL, code, verifier)['access_token']  # mismatch did not burn the code


def test_duplicate_grant_type_cannot_skip_literal_callback_binding(web, org_id, metadata):
    from urllib.parse import urlencode
    alias = 'http://localhost:5555/a/../callback'
    metadata['document']['redirect_uris'] = [REDIRECT, alias]
    path, verifier = _start(web, URL)
    code = _approve(web, path, org_id)
    body = urlencode([('grant_type', 'refresh_token'), ('grant_type', 'authorization_code'), ('client_id', URL),
        ('resource', RESOURCE), ('code', code), ('code_verifier', verifier), ('redirect_uri', alias)])
    response = web.post('/token', content=body, headers={'Content-Type':'application/x-www-form-urlencoded'})
    assert response.status_code == 400 and 'access_token' not in response.json()
    assert _tokens(web, URL, code, verifier)['access_token']


@pytest.mark.parametrize('enabled', [True, False])
def test_official_sdk_uses_cimd_or_legacy_registration_from_discovery(web, pg_conn, org_id, metadata, monkeypatch, enabled):
    _exercise_sdk_client(web, org_id, monkeypatch, enabled, URL)


def _exercise_sdk_client(web, org_id, monkeypatch, enabled, metadata_url, consent_scopes=()):
    import asyncio
    from urllib.parse import parse_qs, urlsplit
    import anyio
    import httpx2
    from mcp.client.auth.oauth2 import OAuthClientProvider
    from mcp.shared.auth import AuthorizationCodeResult, OAuthClientMetadata

    monkeypatch.setattr(settings, 'mcp_cimd_enabled', enabled)
    requests, callbacks = [], []
    class Storage:
        tokens = None
        info = None
        async def get_tokens(self): return self.tokens
        async def set_tokens(self, tokens): self.tokens = tokens
        async def get_client_info(self): return self.info
        async def set_client_info(self, info): self.info = info
    class Transport(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request):
            requests.append(request.url.path)
            response = await anyio.to_thread.run_sync(lambda: web.request(request.method, str(request.url),
                headers=dict(request.headers), content=request.content, follow_redirects=False))
            return httpx2.Response(response.status_code, headers=response.headers, content=response.content, request=request)
    async def redirect(url):
        def approve():
            started = web.get(url, follow_redirects=False)
            assert started.status_code == 302, started.text
            consent_path = urlsplit(started.headers['location']).path
            approval_page = web.get(consent_path)
            for permission in consent_scopes:
                assert f'name="{permission}"' in approval_page.text
            result = web.post(urlsplit(started.headers['location']).path,
                              data={'decision':'approve', 'org_id':org_id, **{s:'yes' for s in consent_scopes}}, follow_redirects=False)
            assert result.status_code == 303, result.text
            values = parse_qs(urlsplit(result.headers['location']).query)
            callbacks.append(AuthorizationCodeResult(code=values['code'][0], state=values['state'][0],
                                                     iss=values.get('iss', [None])[0]))
        await anyio.to_thread.run_sync(approve)
    async def callback(): return callbacks.pop()
    storage = Storage()
    async def scenario():
        provider = OAuthClientProvider(RESOURCE, OAuthClientMetadata(redirect_uris=[REDIRECT],
            client_name='SDK client', token_endpoint_auth_method='none', scope='read'), storage,
            redirect_handler=redirect, callback_handler=callback, client_metadata_url=metadata_url)
        async with httpx2.AsyncClient(transport=Transport(), auth=provider) as client:
            response = await client.post(RESOURCE,
                headers={'Accept':'application/json, text/event-stream', 'MCP-Protocol-Version':'2025-11-25'},
                json={'jsonrpc':'2.0', 'id':1, 'method':'initialize', 'params':{'protocolVersion':'2025-11-25',
                      'capabilities':{}, 'clientInfo':{'name':'CIMD SDK test', 'version':'1'}}})
            assert response.status_code == 200, response.text
            assert response.json()['result']['protocolVersion'] == '2025-11-25'
    asyncio.run(scenario())
    assert (storage.info.client_id == metadata_url) is enabled
    assert ('/register' in requests) is not enabled
    assert set(storage.tokens.scope.split()) == {'read', *consent_scopes}
    assert 'projects' in _result(_call(web, storage.tokens.access_token, 'list_projects'))
    return storage.tokens
