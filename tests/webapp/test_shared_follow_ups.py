from datetime import datetime, timedelta, timezone
from uuid import uuid4

from tests.test_attention_calibration import findings
from pmo_agents.portfolio_intelligence import shared_follow_ups
from pmo_agents.portfolio_intelligence.attention_view import AttentionView


def test_shared_follow_up_form_and_owner_acceptance(client, pg_conn, org_id, test_user):
    item = findings(pg_conn, org_id, 1)[0]
    url = f'/orgs/{org_id}/today/items/finding/{item}'
    page = client.get(url)
    assert page.status_code == 200 and 'Assign shared follow-through' in page.text
    due = (datetime.now(timezone.utc)+timedelta(days=3)).date().isoformat()
    assert client.post(f'/orgs/{org_id}/attention/finding/{item}/assign-follow-up', data={
        'owner':test_user['id'], 'review_on':due, 'note':'Confirm delivery', 'request_id':str(uuid4())}, follow_redirects=False).status_code == 303
    page = client.get(url)
    assert 'Accept responsibility' in page.text and 'Confirm delivery' in page.text
    rid = pg_conn.execute('SELECT id FROM follow_up_reviews WHERE org_id=%s AND coordination_state IS NOT NULL', (org_id,)).fetchone()['id']
    assert client.post(f'/orgs/{org_id}/attention/shared-reviews/{rid}/change', data={
        'version':1,'action':'acknowledge','note':'Accepted','request_id':str(uuid4())}, follow_redirects=False).status_code == 303
    page = client.get(url)
    assert 'Record completed follow-through' in page.text and 'Evidence of completion' in page.text
    shared_follow_ups.promote_due(pg_conn, org_id, datetime.now(timezone.utc)+timedelta(days=5))
    reminder = pg_conn.execute("SELECT id FROM portfolio_findings WHERE org_id=%s AND headline='Shared follow-up is due'", (org_id,)).fetchone()['id']
    page = client.get(f'/orgs/{org_id}/today/items/finding/{reminder}')
    assert page.status_code == 200 and 'Record completed follow-through' in page.text
    assert f'/reviews/{rid}/finish' not in page.text
    queue_item = next(i for i in AttentionView(pg_conn, org_id, test_user['id']).queue(30) if str(i['id']) == str(reminder))
    assert queue_item.get('shared_follow_up') and not queue_item.get('personal_follow_up')
    assert client.post(f'/orgs/{org_id}/attention/findings/{reminder}/status', data={'status':'resolved'}, follow_redirects=False).status_code == 400


def test_bad_shared_assignment_is_rejected(client, org_id, pg_conn):
    item = findings(pg_conn, org_id, 1)[0]
    due = (datetime.now(timezone.utc)+timedelta(days=2)).date().isoformat()
    assert client.post(f'/orgs/{org_id}/attention/finding/{item}/assign-follow-up', data={
        'owner':str(uuid4()), 'review_on':due, 'note':'No member', 'request_id':str(uuid4())}).status_code == 400
