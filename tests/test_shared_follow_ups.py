import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from pmo_agents.portfolio_intelligence import shared_follow_ups as shared
from pmo_agents.portfolio_intelligence import personal_follow_ups
from tests.test_attention_calibration import findings
from tests.test_portfolio_reasoning import _owner, _message


def request():
    return str(uuid4())


@pytest.fixture
def assigned(pg_conn, org_id, member_id):
    actor = _owner(pg_conn, org_id)
    item = findings(pg_conn, org_id, 1)[0]
    due = datetime.now(timezone.utc) + timedelta(days=2)
    rid = shared.create(pg_conn, org_id, actor, 'finding', item, member_id, due, 'Confirm delivery acceptance', request())
    return actor, item, rid, due


def test_acknowledgment_handoff_completion_history_and_original_stays_open(pg_conn, org_id, member_id, assigned):
    actor, item, rid, due = assigned
    shared.change(pg_conn, org_id, member_id, rid, 1, 'acknowledge', 'I will check', request())
    shared.change(pg_conn, org_id, member_id, rid, 2, 'handoff', 'Manager takes over', request(), owner=actor)
    row = shared.for_item(pg_conn, org_id, actor, 'finding', item)[0]
    assert row['coordination_state'] == 'assigned'
    with pytest.raises(ValueError):
        shared.change(pg_conn, org_id, actor, rid, 3, 'complete', 'Done', request())
    shared.change(pg_conn, org_id, actor, rid, 3, 'acknowledge', 'I accept', request())
    evidence = _message(pg_conn, org_id, 'Delivery accepted by customer.')
    shared.change(pg_conn, org_id, actor, rid, 4, 'complete', 'Acceptance checked', request(), evidence_id=evidence)
    row = shared.for_item(pg_conn, org_id, actor, 'finding', item)[0]
    assert row['coordination_state'] == row['status'] == 'completed'
    assert [e['action'] for e in row['history']] == ['assigned','acknowledge','handoff','acknowledge','complete']
    assert pg_conn.execute('SELECT status FROM portfolio_findings WHERE id=%s', (item,)).fetchone()['status'] == 'open'


def test_request_retries_are_idempotent_and_stale_updates_fail(pg_conn, org_id, member_id, assigned):
    actor, item, rid, due = assigned
    key = request()
    shared.change(pg_conn, org_id, member_id, rid, 1, 'acknowledge', 'Accepted', key)
    shared.change(pg_conn, org_id, member_id, rid, 1, 'acknowledge', 'Accepted', key)
    with pytest.raises(ValueError):
        shared.change(pg_conn, org_id, member_id, rid, 1, 'acknowledge', 'Different request', key)
    with pytest.raises(ValueError):
        shared.change(pg_conn, org_id, actor, rid, 1, 'cancel', 'Old browser tab', request())
    assert len(shared.for_item(pg_conn, org_id, actor, 'finding', item)[0]['history']) == 2


def test_only_recipient_acknowledges_and_creator_can_cancel(pg_conn, org_id, member_id, assigned):
    actor, item, rid, due = assigned
    with pytest.raises(ValueError):
        shared.change(pg_conn, org_id, actor, rid, 1, 'acknowledge', 'Accepting for someone else', request())
    shared.change(pg_conn, org_id, actor, rid, 1, 'cancel', 'No longer required', request())
    with pytest.raises(ValueError):
        shared.change(pg_conn, org_id, member_id, rid, 2, 'acknowledge', 'Too late', request())


def test_blocking_and_resuming_require_owner(pg_conn, org_id, member_id, assigned):
    actor, item, rid, due = assigned
    shared.change(pg_conn, org_id, member_id, rid, 1, 'acknowledge', 'Accepted', request())
    shared.change(pg_conn, org_id, member_id, rid, 2, 'block', 'Waiting on customer', request())
    shared.change(pg_conn, org_id, member_id, rid, 3, 'acknowledge', 'Customer responded', request())
    assert shared.for_item(pg_conn, org_id, actor, 'finding', item)[0]['coordination_state'] == 'acknowledged'


def test_create_retry_and_duplicate_item(pg_conn, org_id, member_id):
    actor, item = _owner(pg_conn, org_id), findings(pg_conn, org_id, 1)[0]
    due, key = datetime.now(timezone.utc)+timedelta(days=3), request()
    rid = shared.create(pg_conn, org_id, actor, 'finding', item, member_id, due, 'Review', key)
    assert shared.create(pg_conn, org_id, actor, 'finding', item, member_id, due, 'Review', key) == rid
    with pytest.raises(ValueError):
        shared.create(pg_conn, org_id, actor, 'finding', item, member_id, due, 'Changed', key)
    with pytest.raises(ValueError):
        shared.create(pg_conn, org_id, actor, 'finding', item, member_id, due, 'Another', request())


def test_due_and_owner_departure_survive_repeated_worker_passes(pg_conn, org_id, member_id, assigned):
    actor, item, rid, due = assigned
    assert shared.promote_due(pg_conn, org_id, due+timedelta(days=1)) == 1
    assert shared.promote_due(pg_conn, org_id, due+timedelta(days=2)) == 0
    marker = json.dumps([{'follow_up_review_id':rid}])
    assert pg_conn.execute('SELECT count(*) AS n FROM portfolio_findings WHERE evidence_refs @> %s::jsonb', (marker,)).fetchone()['n'] == 1
    pg_conn.execute('DELETE FROM user_orgs WHERE org_id=%s AND user_id=%s', (org_id,member_id))
    row = shared.for_item(pg_conn, org_id, actor, 'finding', item)[0]
    assert row['orphaned'] and row['coordination_state'] == 'assigned'
    shared.change(pg_conn, org_id, actor, rid, 1, 'handoff', 'Recover orphaned work', request(), owner=actor)
    assert not shared.for_item(pg_conn, org_id, actor, 'finding', item)[0]['orphaned']


def test_private_evidence_cannot_be_assigned_to_another_person(pg_conn, org_id, member_id):
    actor, item = _owner(pg_conn, org_id), findings(pg_conn, org_id, 1)[0]
    mid = _message(pg_conn, org_id, 'Private commitment', owner=actor)
    pg_conn.execute('UPDATE portfolio_findings SET evidence_refs=%s::jsonb WHERE id=%s', (json.dumps([{'message_id':mid}]),item))
    with pytest.raises(ValueError):
        shared.create(pg_conn, org_id, actor, 'finding', item, member_id, datetime.now(timezone.utc)+timedelta(days=1), 'Private review', request())


def test_revoked_source_hides_history_and_blocks_stale_action(pg_conn, org_id, member_id, assigned):
    actor, item, rid, due = assigned
    mid = _message(pg_conn, org_id, 'Supporting evidence')
    refs = json.dumps([{'message_id':mid}])
    pg_conn.execute('UPDATE portfolio_findings SET evidence_refs=%s::jsonb WHERE id=%s', (refs,item))
    pg_conn.execute('UPDATE follow_up_reviews SET evidence_refs=%s::jsonb WHERE id=%s', (refs,rid))
    pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s", (mid,))
    with pytest.raises(ValueError):
        shared.change(pg_conn, org_id, member_id, rid, 1, 'acknowledge', 'Stale form', request())


def test_completion_rejects_unreadable_evidence(pg_conn, org_id, member_id, assigned):
    actor, item, rid, due = assigned
    shared.change(pg_conn, org_id, member_id, rid, 1, 'acknowledge', 'Accepted', request())
    mid = _message(pg_conn, org_id, 'Private result', owner=actor)
    with pytest.raises(ValueError):
        shared.change(pg_conn, org_id, member_id, rid, 2, 'complete', 'Result', request(), evidence_id=mid)


def test_departure_before_due_is_flagged_and_existing_refresh_includes_shared(pg_conn, org_id, member_id, assigned):
    actor, item, rid, due = assigned
    pg_conn.execute('DELETE FROM user_orgs WHERE org_id=%s AND user_id=%s', (org_id,member_id))
    assert personal_follow_ups.promote_due(pg_conn, org_id) == 1
    assert pg_conn.execute("SELECT count(*) AS n FROM portfolio_findings WHERE headline='Shared follow-up needs an owner'").fetchone()['n'] == 1


def test_memory_recovers_responsibility_and_wakes_at_due_time_without_new_evidence(pg_conn, org_id, member_id, assigned):
    from pmo_agents import portfolio_reasoning, reasoning_revisions
    from tests.test_portfolio_reasoning import Model
    from pmo_agents.portfolio_intelligence.longitudinal_memory import build_memory, format_memory_context
    actor, item, rid, due = assigned
    now = datetime.now(timezone.utc)
    report = build_memory(pg_conn, org_id, actor, as_of=now)
    assert report['shared_follow_up_count'] == 1
    assert report['shared_follow_ups'][0]['owner_id'] == member_id
    assert 'Confirm delivery acceptance' in format_memory_context(report)
    assert reasoning_revisions.next_boundary(pg_conn, org_id, now) == due
    model = Model(lambda t: [])
    portfolio_reasoning.run_pass(pg_conn, org_id, llm_client=model, now=now)
    assert 'Confirm delivery acceptance' in model.turns[0]['longitudinal_memory']
    portfolio_reasoning.run_pass(pg_conn, org_id, llm_client=model, now=due+timedelta(minutes=1))
    assert 'overdue' in model.turns[-1]['longitudinal_memory'] and len(model.turns) == 2


def test_private_obligation_does_not_enter_shared_or_other_members_memory(pg_conn, org_id, member_id):
    actor, item = _owner(pg_conn, org_id), findings(pg_conn, org_id, 1)[0]
    mid = _message(pg_conn, org_id, 'Personal evidence', owner=actor)
    pg_conn.execute('UPDATE portfolio_findings SET evidence_refs=%s::jsonb WHERE id=%s', (json.dumps([{'message_id':mid}]),item))
    now = datetime.now(timezone.utc)
    shared.create(pg_conn, org_id, actor, 'finding', item, actor, now+timedelta(days=1), 'Confidential follow-through', request())
    assert shared.memory(pg_conn, org_id, None, now)['count'] == 0
    assert shared.memory(pg_conn, org_id, member_id, now)['count'] == 0
    assert shared.memory(pg_conn, org_id, actor, now)['count'] == 1
