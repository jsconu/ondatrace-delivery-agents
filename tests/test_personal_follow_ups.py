from datetime import datetime, timedelta, timezone
import json

import pytest

from pmo_agents.portfolio_intelligence import personal_follow_ups as reviews
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.follow_ups import schedule_follow_up, fetch_due_follow_ups
from tests.test_attention_calibration import findings
from tests.test_source_acl import owner
from tests.test_workspace_discovery import _message


def test_scheduled_review_becomes_private_due_item_without_resolving_original(pg_conn, org_id, member_id):
    other = owner(pg_conn, org_id)
    fid = findings(pg_conn, org_id, 1)[0]
    at = datetime.now(timezone.utc) + timedelta(days=2)
    rid = reviews.schedule(pg_conn, org_id, member_id, 'finding', fid, at, 'Check the vendor response')
    assert reviews.promote_due(pg_conn, org_id) == 0
    assert reviews.promote_due(pg_conn, org_id, at + timedelta(seconds=1)) == 1
    assert reviews.promote_due(pg_conn, org_id, at + timedelta(seconds=2)) == 0
    my_view = AttentionView(pg_conn, org_id, member_id)
    reminder, = [i for i in my_view.queue() if i.get('personal_follow_up')]
    assert reminder['only_you'] and my_view.item('finding', reminder['id'])['personal_follow_up']['entity_id']
    assert AttentionView(pg_conn, org_id, other).item('finding', reminder['id']) is None
    with pytest.raises(ValueError):
        reviews.finish(pg_conn, org_id, other, rid, 'completed', 'Done')
    reviews.finish(pg_conn, org_id, member_id, rid, 'completed', 'Vendor confirmed delivery; checked the source')
    assert pg_conn.execute('SELECT status FROM portfolio_findings WHERE id = %s', (fid,)).fetchone()['status'] == 'open'
    assert pg_conn.execute('SELECT status FROM portfolio_findings WHERE id = %s', (reminder['id'],)).fetchone()['status'] == 'resolved'
    did = str(pg_conn.execute('SELECT id FROM decision_records WHERE org_id = %s', (org_id,)).fetchone()['id'])
    assert AttentionView(pg_conn, org_id, other).item('decision', did) is None


def test_review_retains_revoked_evidence_and_can_be_cancelled(pg_conn, org_id, member_id):
    fid = findings(pg_conn, org_id, 1)[0]
    mid = _message(pg_conn, org_id, 'slack', 'Author', 'Source')
    pg_conn.execute('UPDATE portfolio_findings SET evidence_refs = %s::jsonb WHERE id = %s', (json.dumps([{'message_id': mid}]), fid))
    at = datetime.now(timezone.utc) + timedelta(days=2)
    rid = reviews.schedule(pg_conn, org_id, member_id, 'finding', fid, at, 'Review evidence')
    with pytest.raises(ValueError):
        reviews.schedule(pg_conn, org_id, member_id, 'finding', fid, at, 'Duplicate')
    pg_conn.execute("UPDATE inbox_messages SET access_mode = 'revoked' WHERE id = %s", (mid,))
    reviews.promote_due(pg_conn, org_id, at + timedelta(seconds=1))
    assert AttentionView(pg_conn, org_id, member_id).count() == 0
    with pytest.raises(ValueError):
        reviews.finish(pg_conn, org_id, member_id, rid, 'completed', 'Done')
    reviews.finish(pg_conn, org_id, member_id, rid, 'cancelled', 'Source unavailable')
    assert pg_conn.execute('SELECT status FROM follow_up_reviews WHERE id = %s', (rid,)).fetchone()['status'] == 'cancelled'


def test_due_promotion_is_scoped_to_one_organization(pg_conn, org_id):
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other org') RETURNING id").fetchone()['id'])
    now = datetime.now(timezone.utc)
    a = schedule_follow_up(pg_conn, org_id=org_id, entity_type='test', reason='Review', review_at=now)
    b = schedule_follow_up(pg_conn, org_id=other, entity_type='test', reason='Review', review_at=now)
    assert [str(r['id']) for r in fetch_due_follow_ups(pg_conn, now, org_id=org_id)] == [a]
    assert pg_conn.execute('SELECT status FROM follow_up_reviews WHERE id = %s', (b,)).fetchone()['status'] == 'scheduled'
