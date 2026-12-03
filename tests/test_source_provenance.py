from datetime import datetime, timezone

from pmo_agents.connectors.base import ExternalComm, ExternalTask
from pmo_agents.connectors.tools import insert_inbox_message_from_external, upsert_task_from_external
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.state_change_proposals import create_state_change_proposal
from tests.test_execution_graph import project


def test_native_source_link_and_claim_excerpt_survive_ingestion(pg_conn, org_id, member_id):
    url = 'https://outlook.office.com/mail/deeplink/read/message-123'
    mid = insert_inbox_message_from_external(pg_conn, org_id, 'test-source', 'outlook_email',
        ExternalComm('123', 'Owner', 'Context. Delivery is October 20, 2026.', datetime.now(timezone.utc), source_url=url), owner_user_id=member_id)
    pid = project(pg_conn, org_id, 'Launch')
    prop = create_state_change_proposal(pg_conn, org_id=org_id, project_id=pid, target_type='project',
        field_name='target_completion_date', proposed_value='2026-10-20', rationale='Source date',
        evidence_refs=[{'message_id': mid, 'excerpt': 'Delivery is October 20, 2026.'}])
    detail = AttentionView(pg_conn, org_id, member_id).item('proposal', prop)
    assert detail['evidence'][0]['url'] == url
    assert detail['evidence'][0]['excerpt'] == 'Delivery is October 20, 2026.'
    stranger = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('stranger-url@example.com', 'x') RETURNING id").fetchone()['id'])
    assert AttentionView(pg_conn, org_id, stranger).item('proposal', prop) is None


def test_jira_task_link_is_stored_with_observed_values(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Launch')
    task_id, _ = upsert_task_from_external(pg_conn, pid, 'test', ExternalTask('API-1', 'Ship', 'Owner', 'doing',
                          source_url='https://example.atlassian.net/browse/API-1'), 'in_progress')
    row = pg_conn.execute('SELECT * FROM task_sources WHERE task_id = %s', (task_id,)).fetchone()
    assert row['url'].endswith('/browse/API-1') and row['observed_values']['status'] == 'in_progress'


def test_slack_permalink_lookup_failure_keeps_evidence():
    from pmo_agents.connectors.slack_adapter import SlackCommsConnector
    from pmo_agents.connectors.errors import SlackApiError
    from tests.fixtures.slack_fixtures import FakeSlackClient
    fake = FakeSlackClient()
    fake.scripted_messages = [{'ts': '1234.000001', 'text': 'Evidence', 'user': 'U1'}]
    adapter = SlackCommsConnector({'channel_id': 'C1'}, {'bot_token': 'test'}, slack_client=fake)
    assert adapter.pull_comms()[0].source_url == 'https://example.slack.com/archives/C1/p1234000001'
    def fail(*args):
        raise SlackApiError('rate_limited')
    fake.get_permalink = fail
    comm, = adapter.pull_comms()
    assert comm.body == 'Evidence' and comm.source_url is None


def test_mcp_can_carry_provider_native_links():
    from pmo_agents.connectors.mcp_adapter import map_comm, map_task
    url = 'https://example.com/record/1'
    raw = dict(external_id='1', title='Title', status='done', body='Body', occurred_at='2026-09-30T00:00:00+00:00', webUrl=url)
    assert map_comm(raw, {'source_url': 'webUrl'}).source_url == url
    assert map_task(raw, {'source_url': 'webUrl'}).source_url == url
