from datetime import datetime, timedelta, timezone

from tests.test_attention_calibration import findings
from pmo_agents.portfolio_intelligence.attention_view import AttentionView


def test_schedule_promote_complete_and_keep_original_open(client, pg_conn, org_id, member_user):
    fid = findings(pg_conn, org_id, 1)[0]
    when = (datetime.now(timezone.utc) + timedelta(days=3)).date().isoformat()
    url = f'/orgs/{org_id}/attention/finding/{fid}/schedule-review'
    assert client.post(url, data={'review_on': when, 'reason': 'Check delivery'}, follow_redirects=False).status_code == 303
    assert 'Cancel review' in client.get(f'/orgs/{org_id}/today/items/finding/{fid}').text
    pg_conn.execute("UPDATE follow_up_reviews SET review_at = now() - interval '1 day' WHERE org_id = %s", (org_id,))
    assert client.post(f'/orgs/{org_id}/attention/reviews/refresh', follow_redirects=False).status_code == 303
    rid = str(pg_conn.execute('SELECT id FROM follow_up_reviews WHERE org_id = %s', (org_id,)).fetchone()['id'])
    reminder = pg_conn.execute(
        "SELECT id FROM portfolio_findings WHERE org_id = %s AND evidence_refs @> %s::jsonb",
        (org_id, f'[{{"follow_up_review_id":"{rid}"}}]'),
    ).fetchone()
    assert reminder
    reminder_url = f"/orgs/{org_id}/today/items/finding/{reminder['id']}"
    owner_page = client.get(reminder_url)
    assert 'Your scheduled review is due' in owner_page.text
    assert 'Only you can see this' in owner_page.text
    assert AttentionView(pg_conn, org_id, member_user['id']).item('finding', str(reminder['id'])) is None

    note = 'Checked the updated plan'
    assert client.post(
        f'/orgs/{org_id}/attention/reviews/{rid}/finish',
        data={'status': 'completed', 'note': note},
        follow_redirects=False,
    ).status_code == 303
    assert pg_conn.execute('SELECT status FROM portfolio_findings WHERE id = %s', (fid,)).fetchone()['status'] == 'open'
    assert pg_conn.execute(
        'SELECT status FROM portfolio_findings WHERE id = %s', (reminder['id'],)
    ).fetchone()['status'] == 'resolved'

    decision = pg_conn.execute(
        "SELECT * FROM decision_records WHERE org_id = %s AND decision_text LIKE 'Personal review completed:%%'",
        (org_id,),
    ).fetchone()
    assert decision and decision['rationale'] == note
    assert decision['actor'] == 'test-user@example.com'
    assert any(ref.get('follow_up_review_id') == rid for ref in decision['evidence_refs'])
    decision_url = f"/orgs/{org_id}/today/items/decision/{decision['id']}"
    assert client.get(decision_url).status_code == 200
    assert AttentionView(pg_conn, org_id, member_user['id']).item('decision', str(decision['id'])) is None


def test_cancellation_stays_reachable_when_original_evidence_is_revoked(client, pg_conn, org_id):
    import json
    from tests.test_workspace_discovery import _message
    fid = findings(pg_conn, org_id, 1)[0]
    mid = _message(pg_conn, org_id, 'slack', 'Private author', 'Confidential content')
    pg_conn.execute('UPDATE portfolio_findings SET evidence_refs = %s::jsonb WHERE id = %s', (json.dumps([{'message_id': mid}]), fid))
    when = (datetime.now(timezone.utc) + timedelta(days=3)).date().isoformat()
    client.post(f'/orgs/{org_id}/attention/finding/{fid}/schedule-review', data={'review_on': when, 'reason': 'Secret reason'})
    rid = str(pg_conn.execute('SELECT id FROM follow_up_reviews WHERE org_id = %s', (org_id,)).fetchone()['id'])
    pg_conn.execute("UPDATE inbox_messages SET access_mode = 'revoked' WHERE id = %s", (mid,))
    page = client.get(f'/orgs/{org_id}/today')
    assert 'Your scheduled reviews' in page.text and f'/reviews/{rid}/finish' in page.text
    assert 'Secret reason' not in page.text and 'Confidential content' not in page.text
    assert client.post(f'/orgs/{org_id}/attention/reviews/{rid}/finish', data={'status': 'cancelled', 'note': 'Source unavailable'}, follow_redirects=False).status_code == 303
