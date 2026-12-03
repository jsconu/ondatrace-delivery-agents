from pmo_agents.portfolio_intelligence.execution_graph import refresh_execution_graph
from tests.test_execution_graph import dependency, graph, proposal, risk


def test_today_refresh_and_confirm_vertical_slice(client, pg_conn, org_id):
    a, b, *_ = dependency(pg_conn, org_id)
    risk(pg_conn, a)
    response = client.post(f'/orgs/{org_id}/attention/connections/refresh', follow_redirects=False)
    assert response.status_code == 303
    p = proposal(pg_conn, org_id)
    text = client.get(f'/orgs/{org_id}/today').text
    assert 'Possible connection' in text and 'Confirm relationship' in text and 'Keep separate' in text
    detail = client.get(f"/orgs/{org_id}/today/items/proposal/{p['id']}")
    assert detail.status_code == 200 and 'inferred' in detail.text and 'API ready' in detail.text
    assert 'does not change any task, date, or source record' in detail.text
    response = client.post(f"/orgs/{org_id}/attention/proposals/{p['id']}/review", data={'status': 'accepted'}, follow_redirects=False)
    assert response.status_code == 303 and 'error=' not in response.headers['location']
    assert graph(pg_conn, org_id)['status'] == 'verified'
    assert 'API may affect Launch' in client.get(f'/orgs/{org_id}/today').text
    finding_id = str(
        pg_conn.execute(
            "SELECT id FROM portfolio_findings WHERE org_id = %s AND finding_type = 'cross_project_impact'",
            (org_id,),
        ).fetchone()['id']
    )
    warning = client.get(f"/orgs/{org_id}/today/items/finding/{finding_id}")
    assert 'knock-on effect is still an inference' in warning.text
    assert "does not change either project's plan" in warning.text


def test_task_source_label_is_a_reference_not_a_quotation_through_confirmation(client, pg_conn, org_id):
    a, _, ta, *_ = dependency(pg_conn, org_id)
    risk(pg_conn, a)
    message_id = pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body) "
        "VALUES (%s, 'manual', 'Engineering lead', 'Security review is still pending.') RETURNING id",
        (org_id,),
    ).fetchone()['id']
    pg_conn.execute(
        "INSERT INTO task_sources (task_id, source, source_key, label, inbox_message_id) "
        "VALUES (%s, 'manual', 'engineering-update', 'Engineering update title', %s)",
        (ta, message_id),
    )
    refresh_execution_graph(pg_conn, org_id)
    p = proposal(pg_conn, org_id)
    snapshot = graph(pg_conn, org_id)['evidence_refs']

    def check_reference(url):
        response = client.get(url)
        assert response.status_code == 200
        assert 'Security review is still pending.' in response.text
        assert 'Source reference:</strong> Engineering update title' in response.text
        assert 'Supporting passage:' not in response.text
        assert '<blockquote>' not in response.text

    check_reference(f"/orgs/{org_id}/today/items/proposal/{p['id']}")
    response = client.post(f"/orgs/{org_id}/attention/proposals/{p['id']}/review",
                           data={'status': 'accepted'}, follow_redirects=False)
    assert response.status_code == 303 and 'error=' not in response.headers['location']
    assert graph(pg_conn, org_id)['status'] == 'verified'
    assert graph(pg_conn, org_id)['evidence_refs'] == snapshot
    finding = pg_conn.execute(
        "SELECT id FROM portfolio_findings WHERE org_id = %s AND finding_type = 'cross_project_impact'",
        (org_id,),
    ).fetchone()
    check_reference(f"/orgs/{org_id}/today/items/finding/{finding['id']}")


def test_today_rejection_persists_and_repeated_post_is_handled(client, pg_conn, org_id):
    dependency(pg_conn, org_id)
    refresh_execution_graph(pg_conn, org_id)
    p = proposal(pg_conn, org_id)
    url = f"/orgs/{org_id}/attention/proposals/{p['id']}/review"
    assert client.post(url, data={'status': 'rejected'}, follow_redirects=False).status_code == 303
    assert client.post(url, data={'status': 'rejected'}, follow_redirects=False).status_code == 303
    client.post(f'/orgs/{org_id}/attention/connections/refresh')
    assert graph(pg_conn, org_id)['status'] == 'rejected'
    assert 'Confirm relationship' not in client.get(f'/orgs/{org_id}/today').text


def test_scope_blocks_review_of_an_unrelated_connection(member_client, pg_conn, org_id, member_user):
    from pmo_agents.project_members import set_project_member
    from tests.test_execution_graph import project
    dependency(pg_conn, org_id)
    mine = project(pg_conn, org_id, 'Mine')
    set_project_member(pg_conn, org_id, mine, member_user['id'], 'manager')
    pg_conn.execute('UPDATE user_orgs SET can_access_portfolio = false WHERE user_id = %s', (member_user['id'],))
    refresh_execution_graph(pg_conn, org_id)
    p = proposal(pg_conn, org_id)
    response = member_client.post(f"/orgs/{org_id}/attention/proposals/{p['id']}/review", data={'status': 'accepted'}, follow_redirects=False)
    assert response.status_code == 303 and 'available' in response.headers['location']
    assert graph(pg_conn, org_id)['status'] == 'inferred'


def test_stale_connection_refusal_shows_one_accessible_error(client, pg_conn, org_id):
    dependency(pg_conn, org_id)
    refresh_execution_graph(pg_conn, org_id)
    p = proposal(pg_conn, org_id)
    pg_conn.execute('DELETE FROM task_dependencies WHERE task_id IN '
                    '(SELECT t.id FROM tasks t JOIN projects p ON p.id = t.project_id WHERE p.org_id = %s)', (org_id,))
    response = client.post(f"/orgs/{org_id}/attention/proposals/{p['id']}/review",
                           data={'status': 'accepted'})
    assert response.status_code == 200
    assert response.text.count('The latest evidence no longer supports this connection.') == 1
    assert response.text.count('role="alert"') == 1
    assert 'Choose Check for updates to refresh the evidence' in response.text
    assert graph(pg_conn, org_id)['status'] == 'inferred'
    refreshed = client.post(f'/orgs/{org_id}/attention/connections/refresh')
    assert f"/today/items/proposal/{p['id']}" not in refreshed.text
    historical = client.get(f"/orgs/{org_id}/today/items/proposal/{p['id']}")
    assert historical.status_code == 200
    assert 'This evidence is no longer current.' in historical.text
    assert 'Confirm relationship' not in historical.text
    assert 'Check for updates' in historical.text and '/today/scan' in historical.text
    assert graph(pg_conn, org_id)['status'] == 'inferred'
    assert not graph(pg_conn, org_id)['currently_observed']
    assert not pg_conn.execute('SELECT 1 FROM project_relationships WHERE org_id = %s', (org_id,)).fetchone()


def test_review_rechecks_personal_source_access_after_page_load(client, pg_conn, org_id, test_user):
    a, _, ta, *_ = dependency(pg_conn, org_id)
    risk(pg_conn, a)
    other_user_id = str(
        pg_conn.execute(
            "INSERT INTO users (email, password_hash) VALUES ('new-mailbox-owner@example.com', 'x') RETURNING id"
        ).fetchone()['id']
    )
    pg_conn.execute('INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)', (other_user_id, org_id))
    message_id = str(
        pg_conn.execute(
            "INSERT INTO inbox_messages (org_id, source, author, body, is_personal, owner_user_id) "
            "VALUES (%s, 'gmail', 'Engineering lead', 'Private dependency context', true, %s) RETURNING id",
            (org_id, test_user['id']),
        ).fetchone()['id']
    )
    pg_conn.execute(
        "INSERT INTO task_sources (task_id, source, source_key, label, inbox_message_id) "
        "VALUES (%s, 'gmail', 'private-dependency', 'Private dependency context', %s)",
        (ta, message_id),
    )
    refresh_execution_graph(pg_conn, org_id)
    p = proposal(pg_conn, org_id)
    detail_url = f"/orgs/{org_id}/today/items/proposal/{p['id']}"
    assert client.get(detail_url).status_code == 200

    # Access changes after the reviewer opened the page. The POST must authorize again instead of
    # trusting the already-rendered Confirm button.
    pg_conn.execute(
        'UPDATE inbox_messages SET owner_user_id = %s WHERE id = %s',
        (other_user_id, message_id),
    )
    response = client.post(
        f"/orgs/{org_id}/attention/proposals/{p['id']}/review",
        data={'status': 'accepted'},
        follow_redirects=False,
    )

    assert response.status_code == 303 and 'available' in response.headers['location']
    assert graph(pg_conn, org_id)['status'] == 'inferred'
    assert not pg_conn.execute(
        'SELECT 1 FROM project_relationships WHERE org_id = %s', (org_id,)
    ).fetchone()
