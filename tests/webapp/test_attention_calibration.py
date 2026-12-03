from tests.test_attention_calibration import findings


def test_usefulness_controls_record_replace_and_reset(client, pg_conn, org_id, test_user):
    fid = findings(pg_conn, org_id, 1)[0]
    page = client.get(f'/orgs/{org_id}/today/items/finding/{fid}')
    assert page.status_code == 200 and 'Was this useful to review?' in page.text
    url = f'/orgs/{org_id}/attention/finding/{fid}/usefulness'
    assert client.post(url, data={'usefulness': '1'}, follow_redirects=False).status_code == 303
    assert client.post(url, data={'usefulness': '-1'}, follow_redirects=False).status_code == 303
    rows = pg_conn.execute('SELECT * FROM attention_feedback WHERE org_id = %s', (org_id,)).fetchall()
    assert len(rows) == 1 and rows[0]['usefulness'] == -1 and str(rows[0]['user_id']) == test_user['id']
    settings = f'/orgs/{org_id}/attention/calibration'
    assert client.post(settings, data={'action': 'disable'}, follow_redirects=False).status_code == 303
    assert client.post(url, data={'usefulness': '1'}, follow_redirects=False).status_code == 400
    assert client.post(settings, data={'action': 'reset'}, follow_redirects=False).status_code == 303
    assert not pg_conn.execute('SELECT 1 FROM attention_feedback WHERE org_id = %s', (org_id,)).fetchone()


def test_priority_rationale_stays_out_of_suggestions_after_personal_reviews(
    client, pg_conn, org_id
):
    ids = findings(pg_conn, org_id, 6)
    for fid in ids[:5]:
        response = client.post(
            f'/orgs/{org_id}/attention/finding/{fid}/usefulness',
            data={'usefulness': '-1'},
            follow_redirects=False,
        )
        assert response.status_code == 303

    detail_url = f'/orgs/{org_id}/today/items/finding/{ids[5]}'
    detail = client.get(detail_url)
    assert detail.status_code == 200
    assert 'Why this priority?' not in detail.text
    assert 'Small adjustment from at least five of your recent usefulness reviews' not in detail.text
    today = client.get(f'/orgs/{org_id}/today').text
    assert '6 things need you.' in today
    assert 'Why this priority?' not in today

    pg_conn.execute("UPDATE portfolio_findings SET severity = 'critical' WHERE id = %s", (ids[5],))
    critical = client.get(detail_url)
    assert critical.status_code == 200
    assert 'badge-critical' in critical.text
    assert 'Small adjustment from at least five of your recent usefulness reviews' not in critical.text
