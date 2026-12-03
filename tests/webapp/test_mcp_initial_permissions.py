"""A read-first grant must not strand a new Claude client without optional consent choices."""
import pytest

from pmo_agents.config import settings
from tests.webapp.test_mcp_scope_step_up import modern_call
from tests.webapp.test_mcp_sign_in import web  # noqa: F401
from tests.webapp.test_mcp_sign_in import _call, _result
from tests.webapp.test_mcp_sign_in import _register, _start, _tokens
from tests.webapp.test_mcp_sign_in import REDIRECT
from tests.webapp.test_mcp_cimd import _exercise_sdk_client
import webapp.main as main


def _read_only_client(web):
    registered = web.post('/register', json={'redirect_uris':[REDIRECT], 'client_name':'Read-first client',
        'token_endpoint_auth_method':'none', 'scope':'read'})
    assert registered.status_code == 201 and registered.json()['scope'] == 'read'
    return registered.json()['client_id']


@pytest.fixture(autouse=True)
def deployment_started_with_decide_enabled(monkeypatch):
    # Production captures these options when constructing McpHttp. Model that startup here;
    # changing only the live flag after the shared test app was built would leave DCR at two scopes.
    monkeypatch.setattr(settings, 'mcp_decide_enabled', True)
    options = main.mcp_http.auth.client_registration_options
    monkeypatch.setattr(options, 'valid_scopes', ['read', 'suggest', 'decide'])
    monkeypatch.setattr(options, 'default_scopes', ['read', 'suggest', 'decide'])


@pytest.mark.parametrize('protocol', ['2025-11-25', '2026-07-28'])
def test_read_first_client_can_see_optional_decide_without_changing_its_registration(web, monkeypatch, protocol):
    monkeypatch.setattr(settings, 'mcp_decide_enabled', True)
    response = modern_call(web, 'invalid-token', 'list_projects', protocol=protocol)
    assert response.status_code == 401
    assert 'scope="read"' in response.headers['www-authenticate']
    path, _ = _start(web, _read_only_client(web), scope='read')
    page = web.get(path)
    assert 'name="suggest"' in page.text and 'name="decide"' in page.text


@pytest.mark.parametrize('chosen', [(), ('decide',), ('suggest','decide')])
def test_official_sdk_offers_decide_but_only_grants_deliberately_chosen_permissions(web, org_id, monkeypatch, chosen):
    monkeypatch.setattr(settings, 'mcp_decide_enabled', True)
    tokens = _exercise_sdk_client(web, org_id, monkeypatch, False,
                                 'https://assistant.example/client.json', consent_scopes=chosen)
    workspace = _result(_call(web, tokens.access_token, 'open_ondatrace'))
    assert workspace['can_decide'] is ('decide' in chosen)
    assert workspace['can_suggest'] is ('suggest' in chosen)


def test_disabled_decide_cannot_be_granted_by_forging_a_hidden_checkbox(web, org_id, monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    client_id = _register(web)
    path, verifier = _start(web, client_id, scope='read')
    monkeypatch.setattr(settings, 'mcp_decide_enabled', False)
    page = web.get(path)
    assert 'name="decide"' not in page.text
    approved = web.post(path, data={'decision':'approve', 'org_id':org_id, 'decide':'yes'}, follow_redirects=False)
    code = parse_qs(urlsplit(approved.headers['location']).query)['code'][0]
    tokens = _tokens(web, client_id, code, verifier)
    assert tokens['scope'] == 'read'


def test_fresh_decide_consent_never_widens_the_older_read_only_token(web, org_id):
    from urllib.parse import parse_qs, urlsplit
    from tests.webapp.test_mcp_sign_in import _approve
    client_id = _register(web)
    path, verifier = _start(web, client_id, scope='read')
    original = _tokens(web, client_id, _approve(web, path, org_id, suggest=False), verifier)
    path, verifier = _start(web, client_id, scope='read')
    approved = web.post(path, data={'decision':'approve', 'org_id':org_id, 'decide':'yes'}, follow_redirects=False)
    code = parse_qs(urlsplit(approved.headers['location']).query)['code'][0]
    upgraded = _tokens(web, client_id, code, verifier)
    assert upgraded['scope'] == 'read decide' and original['scope'] == 'read'
    assert _result(_call(web, original['access_token'], 'open_ondatrace'))['can_decide'] is False
    assert _result(_call(web, upgraded['access_token'], 'open_ondatrace'))['can_decide'] is True


def test_refresh_keeps_each_tokens_explicit_permissions_with_a_read_only_registration(web, org_id, pg_conn):
    from urllib.parse import parse_qs, urlsplit
    from tests.webapp.test_mcp_sign_in import RESOURCE, _approve
    client_id = _read_only_client(web)
    path, verifier = _start(web, client_id, scope='read')
    original = _tokens(web, client_id, _approve(web, path, org_id, suggest=False), verifier)
    path, verifier = _start(web, client_id, scope='read')
    approved = web.post(path, data={'decision':'approve','org_id':org_id,'decide':'yes'}, follow_redirects=False)
    code = parse_qs(urlsplit(approved.headers['location']).query)['code'][0]
    upgraded = _tokens(web, client_id, code, verifier)
    def refresh(token, scope=None):
        return web.post('/token', data={'grant_type':'refresh_token','client_id':client_id,'resource':RESOURCE,
            'refresh_token':token, **({'scope':scope} if scope is not None else {})})
    new = refresh(upgraded['refresh_token'])
    assert new.status_code == 200 and new.json()['scope'] == 'read decide'
    old = refresh(original['refresh_token'])
    assert old.status_code == 200 and old.json()['scope'] == 'read'
    assert refresh(old.json()['refresh_token'], 'read decide').status_code == 400
    reduced = refresh(new.json()['refresh_token'], 'read')
    assert reduced.status_code == 200 and reduced.json()['scope'] == 'read'
    assert refresh(reduced.json()['refresh_token'], 'read decide').status_code == 400
    assert _result(_call(web, reduced.json()['access_token'], 'open_ondatrace'))['can_decide'] is False
    stored = pg_conn.execute("SELECT client_info->>'scope' AS scope FROM mcp_clients WHERE client_id=%s", (client_id,)).fetchone()
    assert stored['scope'] == 'read'  # no registration-row rewrite was needed
