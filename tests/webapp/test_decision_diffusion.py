from tests.test_decision_diffusion import approved_change


def test_follow_through_review_requires_evidence_and_is_undoable(client, pg_conn, org_id):
    approved_change(pg_conn, org_id, confirm=False)
    fid = str(pg_conn.execute('SELECT id FROM portfolio_findings WHERE org_id = %s', (org_id,)).fetchone()['id'])
    text = client.get(f'/orgs/{org_id}/today/items/finding/{fid}').text
    assert 'divergent' in text and '2026-10-20' in text and 'Review the originating decision' in text
    url = f'/orgs/{org_id}/attention/findings/{fid}'
    assert client.post(url + '/status', data={'status': 'resolved'}, follow_redirects=False).status_code == 400
    assert client.post(url + '/status', data={'status': 'resolved', 'reason': 'Updated API-1 and checked its delivery date.'}, follow_redirects=False).status_code == 303
    assert client.post(url + '/reopen', follow_redirects=False).status_code == 303
    rows = pg_conn.execute('SELECT * FROM decision_records WHERE org_id = %s', (org_id,)).fetchall()
    assert len(rows) == 3
