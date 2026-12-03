from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

from webapp.main import app
from webapp.deps import get_salesforce_oauth_client
from pmo_agents.connectors.base import ExternalComm, SignalBatch
from pmo_agents.connectors.registry import CONNECTOR_FACTORIES
from pmo_agents.connectors.tools import fetch_enabled_connector


class FakeSalesforceOAuth:
    configured = True

    def build_authorize_url(self, state, redirect_uri):
        return f"https://login.salesforce.test/authorize?state={state}&redirect_uri={redirect_uri}"

    def exchange_code_for_token(self, code, redirect_uri):
        assert code == 'authorization-code'
        assert redirect_uri.endswith('/oauth/salesforce/callback')
        return {
            'access_token': 'oauth-access-secret',
            'refresh_token': 'oauth-refresh-secret',
            'instance_url': 'https://example.my.salesforce.com',
        }

    def refresh_access_token(self, refresh_token):
        raise AssertionError('initial connect should not refresh')


def test_salesforce_browser_oauth_creates_private_refreshable_source_and_reads_first_batch(
    client, pg_conn, org_id, test_user, monkeypatch,
):
    class Adapter:
        def __init__(self, config, credentials):
            assert config['auth_mode'] == 'oauth'
            assert credentials['access_token'] == 'oauth-access-secret'
            self.config = config
        def list_accounts(self):
            return [{'id': '001000000000001AAA', 'name': 'Acme'}, {'id': '001000000000002AAA', 'name': 'Globex'}]
        def pull_comms_batch(self, since, checkpoint):
            assert since is None and checkpoint is None
            assert self.config['account_ids'] == ['001000000000001AAA']   # only the chosen accounts
            return SignalBatch([
                ExternalComm(
                    '006000000000001AAA@2026-10-01T00:00:00Z',
                    None,
                    'Opportunity: Customer launch',
                    datetime(2026, 10, 1, tzinfo=timezone.utc),
                    source_url='https://example.my.salesforce.com/lightning/r/Opportunity/006000000000001AAA/view',
                )
            ])

    oauth = FakeSalesforceOAuth()
    app.dependency_overrides[get_salesforce_oauth_client] = lambda: oauth
    monkeypatch.setitem(CONNECTOR_FACTORIES, 'salesforce_signal', Adapter)

    sources = client.get(f'/orgs/{org_id}/sources')
    assert f'/orgs/{org_id}/sources/salesforce/oauth' in sources.text

    start = client.get(f'/orgs/{org_id}/sources/salesforce/oauth', follow_redirects=False)
    assert start.status_code == 303
    query = parse_qs(urlparse(start.headers['location']).query)
    state = query['state'][0]
    state_row = pg_conn.execute(
        "SELECT * FROM oauth_states WHERE token = %s AND provider = 'salesforce_signal'", (state,)
    ).fetchone()
    assert state_row and str(state_row['user_id']) == test_user['id'] and str(state_row['org_id']) == org_id

    callback = client.get(
        f'/oauth/salesforce/callback?state={state}&code=authorization-code',
        follow_redirects=False,
    )
    connector = pg_conn.execute(
        "SELECT * FROM org_connectors WHERE org_id = %s AND connector_type = 'salesforce_signal'",
        (org_id,),
    ).fetchone()
    # Nothing is read until the accounts are chosen (pilot spec: the shared scope).
    assert callback.status_code == 303 and not connector['enabled']
    assert callback.headers['location'] == f"/orgs/{org_id}/sources/salesforce/{connector['id']}/accounts"
    monkeypatch.setattr('pmo_agents.connectors.native_signals.SalesforceSignalConnector', Adapter)
    picker = client.get(callback.headers['location'])
    assert 'Acme' in picker.text and 'Globex' in picker.text
    chosen = client.post(callback.headers['location'], data={'account_ids': ['001000000000001AAA']},
                         follow_redirects=False)
    assert chosen.status_code == 303 and chosen.headers['location'].startswith(f'/orgs/{org_id}/sources?message=')
    assert connector and connector['config']['auth_mode'] == 'oauth'
    assert 'oauth-access-secret' not in str(connector['credentials'])
    assert 'oauth-refresh-secret' not in str(connector['credentials'])
    decrypted = fetch_enabled_connector(pg_conn, org_id, str(connector['id']), 'signal')
    assert decrypted['credentials'] == {
        'access_token': 'oauth-access-secret',
        'refresh_token': 'oauth-refresh-secret',
    }

    evidence = pg_conn.execute(
        'SELECT * FROM inbox_messages WHERE external_source = %s', (str(connector['id']),)
    ).fetchone()
    assert evidence and evidence['is_personal']
    assert str(evidence['owner_user_id']) == test_user['id']
    assert evidence['source_url'].endswith('/006000000000001AAA/view')

    replay = client.get(
        f'/oauth/salesforce/callback?state={state}&code=authorization-code',
        follow_redirects=False,
    )
    assert replay.status_code == 400


def test_salesforce_oauth_falls_back_to_provisioned_read_token_when_site_not_configured(
    client, org_id,
):
    class Unconfigured:
        configured = False

    app.dependency_overrides[get_salesforce_oauth_client] = lambda: Unconfigured()
    response = client.get(f'/orgs/{org_id}/sources/salesforce/oauth', follow_redirects=False)
    assert response.status_code == 303
    assert response.headers['location'].startswith(f'/orgs/{org_id}/sources/salesforce/connect?error=')
