from datetime import datetime, timezone
from decimal import Decimal

import pytest

from pmo_agents.connectors.base import ExternalComm
from pmo_agents.connectors.slack_lifecycle import apply_message_mutation, revision
from pmo_agents.connectors.tools import insert_inbox_message_from_external, upsert_comm_from_external
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.portfolio_intelligence.claims import record_claim
from pmo_agents.project_signal_agent.tools import fetch_unreviewed_inbox_messages
from pmo_agents.project_evidence import fetch_unextracted_evidence
from pmo_agents.risk_agent.tools import fetch_comms
from pmo_agents.source_access import can_read_messages
from pmo_agents.state_change_proposals import create_state_change_proposal
from tests.fixtures.connector_fixtures import seed_org_connector
from tests.fixtures.portfolio_fixtures import seed_project

TS = '1700000000.000100'
V1 = '1700000100.000100'
V2 = '1700000200.000100'


def source(body='Original promise', version=TS):
    return ExternalComm(TS, 'U1', body, datetime(2023, 11, 14, tzinfo=timezone.utc),
                        source_url='https://example.slack.com/archives/C1/p1700000000000100',
                        source_revision=version)


def edit(body='Revised promise', version=V1):
    return {'subtype': 'message_changed', 'event_ts': version, 'message': {
        'ts': TS, 'user': 'U1', 'text': body, 'edited': {'ts': version},
    }}


def delete(version=V2):
    return {'subtype': 'message_deleted', 'deleted_ts': TS, 'event_ts': version}


def connector(conn, org, project=None, category='signal'):
    return seed_org_connector(conn, org, project, 'slack_'+category, category,
                              config={'channel_id': 'C1'}, credentials={'team_id': 'T1', 'bot_token': 'fake'})


@pytest.mark.parametrize('bad', [None, 123, '', 'NaN', 'Infinity', '1e10', '-1.0001', '1.1234567'])
def test_revision_rejects_non_slack_timestamps(bad):
    assert revision(bad) is None


def test_revision_preserves_microsecond_order():
    assert revision('1700000000.000101') > revision(TS)
    assert revision(TS) == Decimal(TS)


def test_edit_retires_old_inference_and_preserves_restricted_readers(pg_conn, org_id, member_id):
    cid = connector(pg_conn, org_id)
    mid = insert_inbox_message_from_external(pg_conn, org_id, cid, 'slack_signal', source())
    pg_conn.execute("UPDATE inbox_messages SET access_mode = 'restricted', status = 'reviewed' WHERE id = %s", (mid,))
    pg_conn.execute('INSERT INTO source_access_grants VALUES (%s, %s, %s)', (org_id, mid, member_id))
    outsider = str(pg_conn.execute("INSERT INTO users(email, password_hash) VALUES ('other-reader@example.com','x') RETURNING id").fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs(user_id, org_id, is_owner) VALUES (%s, %s, true)', (outsider, org_id))
    pid = seed_project(pg_conn, org_id, 'Launch')
    proposal = create_state_change_proposal(pg_conn, org_id=org_id, project_id=pid,
        target_type='project', field_name='sponsor', proposed_value='Lead', rationale='Original promise',
        inbox_message_id=mid)  # origin alone must remain privacy-bearing after retirement
    assert AttentionView(pg_conn, org_id, member_id).item('proposal', proposal)

    assert apply_message_mutation(pg_conn, org_id, cid, edit())

    fresh = pg_conn.execute('SELECT * FROM inbox_messages WHERE external_source = %s AND external_id = %s', (cid, TS)).fetchone()
    fresh_id = str(fresh['id'])
    assert fresh_id != mid and fresh['body'] == 'Revised promise'
    assert fresh['status'] == 'new' and fresh['access_mode'] == 'restricted'
    assert fresh['source_url'] == source().source_url
    assert not can_read_messages(pg_conn, org_id, member_id, [mid])
    assert can_read_messages(pg_conn, org_id, member_id, [fresh_id])
    assert not can_read_messages(pg_conn, org_id, outsider, [fresh_id])
    assert AttentionView(pg_conn, org_id, member_id).item('proposal', proposal) is None
    assert pg_conn.execute('SELECT status FROM state_change_proposals WHERE id = %s', (proposal,)).fetchone()['status'] == 'open'
    assert pg_conn.execute('SELECT sponsor FROM projects WHERE id = %s', (pid,)).fetchone()['sponsor'] is None
    assert [str(m['id']) for m in fetch_unreviewed_inbox_messages(pg_conn, org_id, 10)] == [fresh_id]
    assert not apply_message_mutation(pg_conn, org_id, cid, edit())
    assert pg_conn.execute('SELECT count(*) AS n FROM inbox_messages WHERE external_source = %s', (cid,)).fetchone()['n'] == 2


def test_edit_does_not_restore_revoked_or_personal_access(pg_conn, org_id, member_id):
    cid = connector(pg_conn, org_id)
    mid = insert_inbox_message_from_external(pg_conn, org_id, cid, 'slack_signal', source(), owner_user_id=member_id)
    pg_conn.execute("UPDATE inbox_messages SET access_mode = 'revoked' WHERE id = %s", (mid,))
    apply_message_mutation(pg_conn, org_id, cid, edit())
    fresh = pg_conn.execute('SELECT * FROM inbox_messages WHERE external_source = %s AND external_id = %s', (cid, TS)).fetchone()
    assert fresh['is_personal'] and str(fresh['owner_user_id']) == member_id
    assert fresh['access_mode'] == 'revoked'
    assert not can_read_messages(pg_conn, org_id, member_id, [str(fresh['id'])])
    assert fetch_unreviewed_inbox_messages(pg_conn, org_id, 10) == []


def test_metadata_only_edit_keeps_the_same_evidence_identity(pg_conn, org_id):
    cid = connector(pg_conn, org_id)
    mid = insert_inbox_message_from_external(pg_conn, org_id, cid, 'slack_signal', source())
    apply_message_mutation(pg_conn, org_id, cid, edit('Original promise'))
    row = pg_conn.execute('SELECT id, source_state FROM inbox_messages WHERE external_source = %s', (cid,)).fetchone()
    assert str(row['id']) == mid and row['source_state'] == 'current'


def test_deletion_retires_derived_content_and_cannot_be_replayed_into_visibility(pg_conn, org_id, member_id):
    cid = connector(pg_conn, org_id)
    mid = insert_inbox_message_from_external(pg_conn, org_id, cid, 'slack_signal', source())
    pid = seed_project(pg_conn, org_id, 'Launch')
    proposal = create_state_change_proposal(pg_conn, org_id=org_id, project_id=pid,
        target_type='project', field_name='sponsor', proposed_value='Lead', rationale='Original promise', inbox_message_id=mid)
    assert apply_message_mutation(pg_conn, org_id, cid, delete())
    assert not can_read_messages(pg_conn, org_id, member_id, [mid])
    assert AttentionView(pg_conn, org_id, member_id).item('proposal', proposal) is None
    assert fetch_unreviewed_inbox_messages(pg_conn, org_id, 10) == []
    assert not apply_message_mutation(pg_conn, org_id, cid, delete())
    assert not apply_message_mutation(pg_conn, org_id, cid, edit(version='1700000300.000100'))
    assert insert_inbox_message_from_external(pg_conn, org_id, cid, 'slack_signal', source()) is None
    # Even an erroneous local attempt to broaden access cannot re-enable a deleted version.
    pg_conn.execute("UPDATE inbox_messages SET access_mode = 'org' WHERE id = %s", (mid,))
    assert not can_read_messages(pg_conn, org_id, member_id, [mid])


def test_unknown_delete_blocks_an_in_flight_import_but_not_another_connector(pg_conn, org_id):
    deleted, other = connector(pg_conn, org_id), connector(pg_conn, org_id)
    apply_message_mutation(pg_conn, org_id, deleted, delete())
    assert insert_inbox_message_from_external(pg_conn, org_id, deleted, 'slack_signal', source()) is None
    assert insert_inbox_message_from_external(pg_conn, org_id, other, 'slack_signal', source())


def test_out_of_order_edits_and_old_imports_do_not_replace_newer_evidence(pg_conn, org_id):
    cid = connector(pg_conn, org_id)
    insert_inbox_message_from_external(pg_conn, org_id, cid, 'slack_signal', source())
    apply_message_mutation(pg_conn, org_id, cid, edit('Newest promise', V2))
    assert not apply_message_mutation(pg_conn, org_id, cid, edit('Older promise', V1))
    assert insert_inbox_message_from_external(pg_conn, org_id, cid, 'slack_signal', source()) is None
    rows = pg_conn.execute("SELECT body FROM inbox_messages WHERE external_source = %s AND source_state = 'current'", (cid,)).fetchall()
    assert [r['body'] for r in rows] == ['Newest promise']


def test_unknown_edit_allows_only_a_history_import_at_the_new_revision(pg_conn, org_id):
    cid = connector(pg_conn, org_id)
    apply_message_mutation(pg_conn, org_id, cid, edit())
    assert insert_inbox_message_from_external(pg_conn, org_id, cid, 'slack_signal', source()) is None
    assert insert_inbox_message_from_external(pg_conn, org_id, cid, 'slack_signal', source('Revised promise', V1))


def test_project_comms_reads_only_current_versions(pg_conn, org_id):
    pid = seed_project(pg_conn, org_id, 'Launch')
    cid = connector(pg_conn, org_id, pid, 'comms')
    upsert_comm_from_external(pg_conn, pid, cid, 'slack_comms', source())
    apply_message_mutation(pg_conn, org_id, cid, edit())
    assert [r['body'] for r in fetch_comms(pg_conn, pid)] == ['Revised promise']
    apply_message_mutation(pg_conn, org_id, cid, delete())
    assert fetch_comms(pg_conn, pid) == []
    assert upsert_comm_from_external(pg_conn, pid, cid, 'slack_comms', source()) is None


def test_wrong_org_and_disabled_connector_cannot_mutate_sources(pg_conn, org_id):
    cid = connector(pg_conn, org_id)
    mid = insert_inbox_message_from_external(pg_conn, org_id, cid, 'slack_signal', source())
    other = str(pg_conn.execute("INSERT INTO orgs(name) VALUES ('Other') RETURNING id").fetchone()['id'])
    assert not apply_message_mutation(pg_conn, other, cid, delete())
    pg_conn.execute('UPDATE org_connectors SET enabled = false WHERE id = %s', (cid,))
    assert not apply_message_mutation(pg_conn, org_id, cid, delete())
    assert pg_conn.execute('SELECT source_state FROM inbox_messages WHERE id = %s', (mid,)).fetchone()['source_state'] == 'current'


@pytest.mark.parametrize('mutation', [edit(), delete()])
def test_retired_sources_cannot_keep_claims_active_or_be_reinterpreted(pg_conn, org_id, mutation):
    cid = connector(pg_conn, org_id)
    mid = insert_inbox_message_from_external(pg_conn, org_id, cid, 'slack_signal', source())
    pid = seed_project(pg_conn, org_id, 'Launch')
    kwargs = dict(org_id=org_id, project_id=pid, subject_type='project', subject_id=pid,
                  predicate='committed_delivery_date', value='2026-10-20', evidence_refs=[{'message_id': mid}])
    claim = record_claim(pg_conn, **kwargs)
    assert claim
    apply_message_mutation(pg_conn, org_id, cid, mutation)
    assert not pg_conn.execute('SELECT active FROM evidence_claims WHERE id = %s', (claim,)).fetchone()['active']
    assert record_claim(pg_conn, **kwargs) is None


@pytest.mark.parametrize('withdrawal', ['revoked', 'owner_departed'])
def test_withdrawn_source_access_stops_classification_and_project_extraction(pg_conn, org_id, member_id, withdrawal):
    cid = connector(pg_conn, org_id)
    mid = insert_inbox_message_from_external(pg_conn, org_id, cid, 'slack_signal', source(), owner_user_id=member_id)
    pid = seed_project(pg_conn, org_id, 'Launch')
    pg_conn.execute('INSERT INTO project_evidence_links(project_id, inbox_message_id) VALUES (%s, %s)', (pid, mid))
    if withdrawal == 'revoked':
        pg_conn.execute("UPDATE inbox_messages SET access_mode = 'revoked' WHERE id = %s", (mid,))
    else:
        pg_conn.execute('DELETE FROM user_orgs WHERE org_id = %s AND user_id = %s', (org_id, member_id))
    assert fetch_unreviewed_inbox_messages(pg_conn, org_id, 10) == []
    assert fetch_unextracted_evidence(pg_conn, pid) == []
