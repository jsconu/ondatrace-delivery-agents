from pmo_agents.portfolio_intelligence.claims import record_claim
from tests.test_semantic_claims import add_claim, delivery_conflict
from tests.test_execution_graph import project


def test_refresh_renders_both_constraints_without_a_choose_value_action(client, pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Customer Launch')
    add_claim(pg_conn, org_id, pid, 'earliest_delivery_date', '2026-10-20')
    add_claim(pg_conn, org_id, pid, 'committed_delivery_date', '2026-10-19')
    response = client.post(f'/orgs/{org_id}/attention/claims/refresh', follow_redirects=False)
    assert response.status_code == 303
    finding = pg_conn.execute("SELECT id FROM portfolio_findings WHERE org_id = %s AND finding_type = 'contradiction'", (org_id,)).fetchone()
    text = client.get(f"/orgs/{org_id}/today/items/finding/{finding['id']}").text
    assert 'earliest delivery date' in text and 'committed delivery date' in text
    assert 'delivery_owner' in text and 'What resolved this?' in text
    assert 'Use this value' not in text
    response = client.post(f"/orgs/{org_id}/attention/findings/{finding['id']}/choose",
                           data={'proposal_id': str(finding['id'])}, follow_redirects=False)
    assert response.status_code == 400


def test_percent_complete_conflict_is_reviewed_without_progress_write(
    client, pg_conn, org_id
):
    pid = project(pg_conn, org_id, 'Progress launch')
    add_claim(
        pg_conn, org_id, pid, 'percent_complete', '50%',
        period_start='2026-10-02', period_end='2026-10-02',
    )
    add_claim(
        pg_conn, org_id, pid, 'percent_complete', '65 percent',
        period_start='2026-10-02', period_end='2026-10-02',
    )

    response = client.post(f'/orgs/{org_id}/attention/claims/refresh', follow_redirects=False)
    assert response.status_code == 303
    finding = pg_conn.execute(
        "SELECT id FROM portfolio_findings WHERE org_id = %s AND finding_type = 'contradiction'",
        (org_id,),
    ).fetchone()
    page = client.get(f"/orgs/{org_id}/today/items/finding/{finding['id']}")
    assert page.status_code == 200
    assert 'Conflicting percent complete for Progress launch' in page.text
    assert '50%' in page.text and '65%' in page.text
    assert 'No source is chosen automatically' in page.text
    assert 'Resolving this review does not write either value into the project or source system.' in page.text
    assert 'Use this value' not in page.text

    status_url = f"/orgs/{org_id}/attention/findings/{finding['id']}/status"
    assert client.post(status_url, data={'status': 'resolved'}, follow_redirects=False).status_code == 400
    resolved = client.post(
        status_url,
        data={'status': 'resolved', 'reason': 'Delivery owners reconciled the source progress readings.'},
        follow_redirects=False,
    )
    assert resolved.status_code == 303
    decision = pg_conn.execute(
        "SELECT * FROM decision_records WHERE org_id = %s ORDER BY created_at DESC, id DESC LIMIT 1",
        (org_id,),
    ).fetchone()
    assert decision['decision_text'] == 'Source conflict resolved'
    assert decision['rationale'] == 'Delivery owners reconciled the source progress readings.'
    assert not pg_conn.execute(
        "SELECT 1 FROM state_change_proposals WHERE org_id = %s", (org_id,)
    ).fetchone()


def test_budget_constraint_is_reviewed_as_two_true_statements_without_budget_write(
    client, pg_conn, org_id
):
    pid = project(pg_conn, org_id, 'Budget launch')
    add_claim(pg_conn, org_id, pid, 'approved_budget', 'USD 500,000')
    add_claim(pg_conn, org_id, pid, 'budget_estimate', '$525k')

    response = client.post(f'/orgs/{org_id}/attention/claims/refresh', follow_redirects=False)
    assert response.status_code == 303
    finding = pg_conn.execute(
        "SELECT id FROM portfolio_findings WHERE org_id = %s AND finding_type = 'contradiction'",
        (org_id,),
    ).fetchone()
    assert finding

    url = f"/orgs/{org_id}/today/items/finding/{finding['id']}"
    page = client.get(url)
    assert page.status_code == 200
    assert 'Budget estimate exceeds approved budget: Budget launch' in page.text
    assert 'approved budget' in page.text and 'budget estimate' in page.text
    assert 'USD 500,000' in page.text and 'USD 525,000' in page.text
    assert 'No source is chosen automatically' in page.text
    assert 'does not change project commitments' in page.text
    assert 'Use this value' not in page.text

    choose = client.post(
        f"/orgs/{org_id}/attention/findings/{finding['id']}/choose",
        data={'proposal_id': str(finding['id'])},
        follow_redirects=False,
    )
    assert choose.status_code == 400

    status_url = f"/orgs/{org_id}/attention/findings/{finding['id']}/status"
    assert client.post(status_url, data={'status': 'resolved'}, follow_redirects=False).status_code == 400
    resolved = client.post(
        status_url,
        data={'status': 'resolved', 'reason': 'Finance and delivery owners agreed a mitigation plan.'},
        follow_redirects=False,
    )
    assert resolved.status_code == 303
    assert not pg_conn.execute(
        'SELECT 1 FROM state_change_proposals WHERE org_id = %s', (org_id,)
    ).fetchone()


def test_resolve_requires_reason_and_undo_preserves_history(client, pg_conn, org_id):
    pid, conflict, finding, _ = delivery_conflict(pg_conn, org_id)
    url = f"/orgs/{org_id}/attention/findings/{finding['id']}"
    assert client.post(url + '/status', data={'status': 'resolved'}, follow_redirects=False).status_code == 400
    assert pg_conn.execute('SELECT status FROM portfolio_findings WHERE id = %s', (finding['id'],)).fetchone()['status'] == 'open'
    response = client.post(url + '/status', data={'status': 'resolved', 'reason': 'Owners agreed a mitigation plan.'}, follow_redirects=False)
    assert response.status_code == 303
    client.post(f'/orgs/{org_id}/attention/claims/refresh')
    assert pg_conn.execute('SELECT status FROM contradiction_records WHERE id = %s', (conflict['id'],)).fetchone()['status'] == 'resolved'
    assert pg_conn.execute('SELECT count(*) AS n FROM portfolio_findings WHERE org_id = %s', (org_id,)).fetchone()['n'] == 1
    assert client.post(url + '/reopen', follow_redirects=False).status_code == 303
    row = pg_conn.execute('SELECT * FROM contradiction_records WHERE id = %s', (conflict['id'],)).fetchone()
    assert row['status'] == 'open' and row['resolved_at'] is None
    decisions = pg_conn.execute('SELECT * FROM decision_records WHERE org_id = %s', (org_id,)).fetchall()
    assert len(decisions) == 2
    assert {d['decision_text'] for d in decisions} == {'Source conflict resolved', 'Source conflict reopened'}
    assert pg_conn.execute('SELECT target_completion_date FROM projects WHERE id = %s', (pid,)).fetchone()['target_completion_date'] is None


def test_dismissal_stays_dismissed_on_refresh(client, pg_conn, org_id):
    _, conflict, finding, _ = delivery_conflict(pg_conn, org_id)
    response = client.post(f"/orgs/{org_id}/attention/findings/{finding['id']}/status",
                           data={'status': 'dismissed'}, follow_redirects=False)
    assert response.status_code == 303
    client.post(f'/orgs/{org_id}/attention/claims/refresh')
    assert pg_conn.execute('SELECT status FROM contradiction_records WHERE id = %s', (conflict['id'],)).fetchone()['status'] == 'dismissed'
    assert pg_conn.execute('SELECT count(*) AS n FROM portfolio_findings WHERE org_id = %s', (org_id,)).fetchone()['n'] == 1


def test_private_conflict_cannot_be_read_or_reviewed_by_org_owner(client, pg_conn, org_id, member_user):
    _, conflict, finding, _ = delivery_conflict(pg_conn, org_id, member_user['id'])
    assert client.get(f"/orgs/{org_id}/today/items/finding/{finding['id']}").status_code == 404
    response = client.post(f"/orgs/{org_id}/attention/findings/{finding['id']}/status",
                           data={'status': 'resolved', 'reason': 'Unauthorized'}, follow_redirects=False)
    assert response.status_code == 303 and 'available' in response.headers['location']
    assert pg_conn.execute('SELECT status FROM contradiction_records WHERE id = %s', (conflict['id'],)).fetchone()['status'] == 'open'
