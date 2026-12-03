from tests.test_longitudinal_memory import history


def test_memory_page_displays_history_and_links_and_keeps_it_private(client,pg_conn,org_id):
    history(pg_conn,org_id,'Long-lived project')
    response = client.get(f'/orgs/{org_id}/long-term-memory')
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store, private'
    assert 'Repeated date revisions' in response.text and 'Long-lived project' in response.text
    assert '/today/items/decision/' in response.text and '28 days' in response.text


def test_review_is_personal_and_can_be_undone(client,pg_conn,org_id,test_user):
    from pmo_agents.portfolio_intelligence.longitudinal_memory import build_memory
    history(pg_conn,org_id)
    key = build_memory(pg_conn,org_id,test_user['id'])['patterns'][0]['key']
    url = f'/orgs/{org_id}/long-term-memory'
    assert client.post(
        url+'/review',
        data={'pattern_key':key,'reason':'wrong_interpretation'},
        follow_redirects=False,
    ).status_code == 303
    assert build_memory(pg_conn,org_id,test_user['id'])['patterns'] == []
    assert 'Show again' in client.get(url).text
    assert client.post(
        url+'/restore',
        data={'pattern_key':key},
        follow_redirects=False,
    ).status_code == 303
    assert len(build_memory(pg_conn,org_id,test_user['id'])['patterns']) == 1


def test_nonmember_cannot_read_or_review_other_org(client,pg_conn):
    oid = str(pg_conn.execute("INSERT INTO orgs(name,is_pilot) VALUES('Other',true) RETURNING id").fetchone()['id'])
    url = f'/orgs/{oid}/long-term-memory'
    assert client.get(url).status_code == 403
    assert client.post(url+'/review',data={'pattern_key':'a'*64,'reason':'not_useful'}).status_code == 403


def test_bad_filters_and_forged_feedback_fail(client,org_id):
    url = f'/orgs/{org_id}/long-term-memory'
    assert client.get(url+'?project_id=not-an-id').status_code == 422
    assert client.post(url+'/review',data={'pattern_key':'a'*64,'reason':'not_useful'}).status_code == 400


def test_record_text_is_escaped_in_history(client,pg_conn,org_id):
    history(pg_conn,org_id,'<script>alert(1)</script>')
    html = client.get(f'/orgs/{org_id}/long-term-memory').text
    assert '<script>alert(1)</script>' not in html and '&lt;script&gt;' in html
