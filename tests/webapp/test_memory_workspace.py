from tests.test_fact_history import _seed
from tests.test_portfolio_reasoning import _message
from tests.test_attention_calibration import findings


def test_review_correct_and_stale_submission(client,pg_conn,org_id,test_user):
    item=findings(pg_conn,org_id,1)[0]
    project=pg_conn.execute('SELECT affected_project_ids FROM portfolio_findings WHERE id=%s',(item,)).fetchone()['affected_project_ids'][0]
    mid,fid=_seed(pg_conn,org_id,project)
    url=f'/orgs/{org_id}/long-term-memory/facts/{fid}'
    page=client.get(url)
    assert page.status_code==200 and 'Inspect supporting evidence' in page.text
    assert page.headers['cache-control']=='no-store, private'
    revision=pg_conn.execute('SELECT max(id) AS id FROM portfolio_fact_revisions WHERE fact_id=%s',(fid,)).fetchone()['id']
    data={'revision':revision,'statement':'Updated interpretation','evidence_id':mid,'reason':'Checked source'}
    response=client.post(url+'/correct',data=data,follow_redirects=False)
    assert response.status_code==303
    assert 'Correction recorded' in client.get(response.headers['location']).text
    assert client.post(url+'/correct',data=data).status_code==400
    assert 'Updated interpretation' in client.get(f'/orgs/{org_id}/long-term-memory').text
    pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s",(mid,))
    assert client.get(url).status_code==404
