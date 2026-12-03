from pmo_agents.state_change_proposals import create_state_change_proposal
from tests.fixtures.portfolio_fixtures import seed_project
from tests.test_workspace_discovery import _message, _suggestion
from pmo_agents.workspace_discovery import refresh_workspace_discovery, fetch_discovery_review


def test_source_controls_and_discovery_actions_apply_permissions(client, pg_conn, org_id, test_user, member_user):
    mid = _message(pg_conn, org_id, 'slack', 'Author', 'Hidden source')
    _suggestion(pg_conn, org_id, mid, 'Secret Launch', 'Hidden rationale')
    refresh_workspace_discovery(pg_conn, org_id)
    cid = str(fetch_discovery_review(pg_conn, org_id)['candidates'][0]['id'])
    assert client.get(f'/orgs/{org_id}/sources').status_code == 200
    response = client.post(f'/orgs/{org_id}/sources/messages/{mid}/access',
                           data={'mode': 'restricted', 'reader_user_ids': member_user['id']}, follow_redirects=False)
    assert response.status_code == 303
    assert 'Secret Launch' not in client.get(f'/orgs/{org_id}/today').text
    for action in ('start', 'dismiss', 'link'):
        response = client.post(f'/orgs/{org_id}/discovery/{cid}/{action}', data={'project_id': cid}, follow_redirects=False)
        assert response.status_code == 404
    assert pg_conn.execute('SELECT count(*) AS n FROM source_access_events WHERE message_id = %s', (mid,)).fetchone()['n'] == 1


def test_restricting_source_immediately_hides_existing_today_item_and_blocks_stale_action(
    client, pg_conn, org_id, test_user, member_user
):
    mid = _message(pg_conn, org_id, 'slack', 'Program lead', 'Move launch to November 1.')
    pid = seed_project(pg_conn, org_id, 'Access-controlled launch', status='finalized')
    proposal_id = create_state_change_proposal(
        pg_conn,
        org_id=org_id,
        project_id=pid,
        target_type='project',
        field_name='target_completion_date',
        proposed_value='2026-11-01',
        rationale='Source named a new date.',
        evidence_refs=[{'source': 'slack', 'message_id': mid}],
    )
    detail_url = f'/orgs/{org_id}/today/items/proposal/{proposal_id}'
    assert detail_url in client.get(f'/orgs/{org_id}/today').text
    assert client.get(detail_url).status_code == 200

    response = client.post(
        f'/orgs/{org_id}/sources/messages/{mid}/access',
        data={'mode': 'restricted', 'reader_user_ids': member_user['id']},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert detail_url not in client.get(f'/orgs/{org_id}/today').text
    hidden = client.get(detail_url)
    assert hidden.status_code == 404
    assert 'Move launch to November 1.' not in hidden.text

    stale = client.post(
        f'/orgs/{org_id}/attention/proposals/{proposal_id}/review',
        data={'status': 'accepted'},
        follow_redirects=False,
    )
    assert stale.status_code == 303 and '/today?error=' in stale.headers['location']
    assert pg_conn.execute(
        'SELECT status FROM state_change_proposals WHERE id = %s', (proposal_id,)
    ).fetchone()['status'] == 'open'
