import json

import pytest

from pmo_agents.source_access import can_read_messages, set_message_access
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.portfolio_intelligence.cross_project import refresh_cross_project_findings
from pmo_agents.schedule.sources import fetch_task_sources, record_task_source
from pmo_agents.state_change_proposals import create_state_change_proposal
from pmo_agents.workspace_discovery import refresh_workspace_discovery, fetch_discovery_review, can_review_candidate
from tests.test_execution_graph import project, task, risk
from tests.test_workspace_discovery import _message, _suggestion


def owner(conn, org):
    uid = str(conn.execute("INSERT INTO users (email, password_hash) VALUES ('acl-owner@example.com', 'x') RETURNING id").fetchone()['id'])
    conn.execute('INSERT INTO user_orgs (user_id, org_id, is_owner) VALUES (%s, %s, true)', (uid, org))
    return uid


def test_intersection_revocation_membership_and_duplicate_grants(pg_conn, org_id, member_id):
    admin = owner(pg_conn, org_id)
    a, b = [_message(pg_conn, org_id, 'slack', 'Author', 'Evidence') for _ in range(2)]
    set_message_access(pg_conn, org_id, a, actor_user_id=admin, mode='restricted', reader_user_ids=[member_id, admin, member_id])
    set_message_access(pg_conn, org_id, b, actor_user_id=admin, mode='restricted', reader_user_ids=[member_id])
    assert can_read_messages(pg_conn, org_id, member_id, [a, b])
    assert not can_read_messages(pg_conn, org_id, admin, [a, b])
    pid = project(pg_conn, org_id, 'Launch')
    prop = create_state_change_proposal(pg_conn, org_id=org_id, project_id=pid, target_type='project',
        field_name='sponsor', proposed_value='Lead', rationale='Evidence', evidence_refs=[{'inbox_message_id': a}, {'message_id': b}])
    view = AttentionView(pg_conn, org_id, member_id)
    assert view.item('proposal', prop) and view.count() == 1
    set_message_access(pg_conn, org_id, b, actor_user_id=admin, mode='revoked')
    assert view.item('proposal', prop) is None and view.count() == 0
    set_message_access(pg_conn, org_id, b, actor_user_id=admin, mode='restricted', reader_user_ids=[member_id])
    pg_conn.execute('DELETE FROM user_orgs WHERE user_id = %s AND org_id = %s', (member_id, org_id))
    assert not can_read_messages(pg_conn, org_id, member_id, [a, b])


def test_personal_ownership_cannot_be_broadened_by_owner(pg_conn, org_id, member_id):
    admin = owner(pg_conn, org_id)
    mid = _message(pg_conn, org_id, 'outlook_email', 'Private', 'Personal')
    pg_conn.execute('UPDATE inbox_messages SET is_personal = true, owner_user_id = %s WHERE id = %s', (member_id, mid))
    with pytest.raises(ValueError):
        set_message_access(pg_conn, org_id, mid, actor_user_id=admin, mode='org')
    with pytest.raises(ValueError):
        set_message_access(pg_conn, org_id, mid, actor_user_id=member_id, mode='restricted', reader_user_ids=[admin])
    set_message_access(pg_conn, org_id, mid, actor_user_id=member_id, mode='org')
    assert not can_read_messages(pg_conn, org_id, admin, [mid])
    assert can_read_messages(pg_conn, org_id, member_id, [mid])


def test_deleted_source_does_not_publish_schedule_or_discovery(pg_conn, org_id, member_id):
    admin = owner(pg_conn, org_id)
    mid = _message(pg_conn, org_id, 'slack', 'Secret author', 'Secret project')
    _suggestion(pg_conn, org_id, mid, 'Secret Launch', 'Confidential')
    refresh_workspace_discovery(pg_conn, org_id)
    cid = str(fetch_discovery_review(pg_conn, org_id, member_id)['candidates'][0]['id'])
    tid = task(pg_conn, project(pg_conn, org_id, 'Task project'), 'Task')
    record_task_source(pg_conn, tid, 'slack', 'Secret author', inbox_message_id=mid, url='https://example.com/source')
    set_message_access(pg_conn, org_id, mid, actor_user_id=admin, mode='restricted', reader_user_ids=[admin])
    assert not fetch_discovery_review(pg_conn, org_id, member_id)['candidates']
    assert not can_review_candidate(pg_conn, org_id, cid, member_id)
    source, = fetch_task_sources(pg_conn, org_id, [tid], member_id)[tid]
    assert source['restricted'] and source['label'] is None and source['url'] is None
    pg_conn.execute('DELETE FROM inbox_messages WHERE id = %s', (mid,))
    assert not can_review_candidate(pg_conn, org_id, cid, admin)
    assert fetch_task_sources(pg_conn, org_id, [tid], admin)[tid][0]['restricted']


def test_propagation_snapshots_risk_evidence_and_retains_review_identity(pg_conn, org_id, member_id):
    admin = owner(pg_conn, org_id)
    a, b = project(pg_conn, org_id, 'API'), project(pg_conn, org_id, 'Launch')
    mid = _message(pg_conn, org_id, 'slack', 'Lead', 'Risk evidence')
    risk(pg_conn, a)
    pg_conn.execute('UPDATE risk_register SET evidence = %s::jsonb WHERE project_id = %s', (json.dumps([{'message_id': mid}]), a))
    pg_conn.execute("INSERT INTO project_relationships (org_id, source_project_id, target_project_id, relationship_type) VALUES (%s, %s, %s, 'dependency')", (org_id, a, b))
    refresh_cross_project_findings(pg_conn, org_id)
    fid = str(pg_conn.execute('SELECT id FROM portfolio_findings WHERE org_id = %s', (org_id,)).fetchone()['id'])
    assert AttentionView(pg_conn, org_id, member_id).item('finding', fid)
    set_message_access(pg_conn, org_id, mid, actor_user_id=admin, mode='revoked')
    assert AttentionView(pg_conn, org_id, member_id).item('finding', fid) is None
    pg_conn.execute("UPDATE risk_register SET evidence = '[]' WHERE project_id = %s", (a,))
    refresh_cross_project_findings(pg_conn, org_id)
    assert pg_conn.execute('SELECT count(*) AS n FROM portfolio_findings WHERE org_id = %s', (org_id,)).fetchone()['n'] == 1
    pg_conn.execute('DELETE FROM risk_register WHERE project_id = %s', (a,))
    pg_conn.execute('DELETE FROM inbox_messages WHERE id = %s', (mid,))
    assert AttentionView(pg_conn, org_id, member_id).item('finding', fid) is None


def test_departed_personal_owner_loses_source_access(pg_conn, org_id, member_id):
    mid = _message(pg_conn, org_id, 'outlook_email', 'Owner', 'Private')
    pg_conn.execute('UPDATE inbox_messages SET is_personal = true, owner_user_id = %s WHERE id = %s', (member_id, mid))
    assert can_read_messages(pg_conn, org_id, member_id, [mid])
    pg_conn.execute('DELETE FROM user_orgs WHERE user_id = %s AND org_id = %s', (member_id, org_id))
    assert not can_read_messages(pg_conn, org_id, member_id, [mid])
