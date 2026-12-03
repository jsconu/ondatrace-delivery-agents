from uuid import uuid4
from pmo_agents.decisions import create_decision


def test_measurement_form_posts_without_changing_decision(client,pg_conn,org_id):
    did=create_decision(pg_conn,org_id=org_id,decision_text='Review vendor')
    page=client.get(f'/orgs/{org_id}/today/items/decision/{did}')
    assert page.status_code==200 and 'Was this useful?' in page.text
    response=client.post(f'/orgs/{org_id}/attention/decision/{did}/pilot-review',
        data={'request_id':str(uuid4()),'assessment':'useful','review_seconds':'45','follow_through':'pending'},follow_redirects=False)
    assert response.status_code==303
    assert pg_conn.execute('SELECT status FROM decision_records WHERE id=%s',(did,)).fetchone()['status']=='active'
    assert pg_conn.execute('SELECT review_seconds FROM pilot_review_measurements').fetchone()['review_seconds']==45


def test_nonpilot_cannot_submit_measurement(client,pg_conn,org_id):
    did=create_decision(pg_conn,org_id=org_id,decision_text='Review vendor')
    pg_conn.execute('UPDATE orgs SET is_pilot=false WHERE id=%s',(org_id,))
    # Access may be stopped by billing before the measurement handler; never records feedback.
    response=client.post(f'/orgs/{org_id}/attention/decision/{did}/pilot-review',
        data={'request_id':str(uuid4()),'assessment':'useful'},follow_redirects=False)
    assert response.status_code in (303,403)
    assert pg_conn.execute('SELECT count(*) AS n FROM pilot_review_measurements').fetchone()['n']==0
