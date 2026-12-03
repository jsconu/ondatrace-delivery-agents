"""Real PostgreSQL write/read paths; scripted model outputs make no quality claim."""
import json
from datetime import timedelta
from pathlib import Path

import pytest

from pmo_agents import fact_history, portfolio_reasoning as pr
from tests.test_portfolio_reasoning import Model, _message, _owner, _label, _remember, DEP, portfolio
from tests.test_relevant_memory_corrections import NOW


def _seed(conn, org, project):
    mid = _message(conn, org, DEP, project)
    pr.run_pass(conn, org, llm_client=Model(lambda t: {'insights': [],
        'remember': [_remember('dep', _label(t, DEP))]}), now=NOW)
    fact = conn.execute("SELECT id FROM portfolio_facts WHERE org_id=%s AND fact_key='dep'", (org,)).fetchone()
    return mid, str(fact['id'])


def test_revisions_preserve_changes_retirement_and_ignore_recall(pg_conn, org_id, portfolio):
    owner = _owner(pg_conn, org_id)
    _, fid = _seed(pg_conn, org_id, portfolio[0])
    pg_conn.execute('UPDATE portfolio_facts SET last_confirmed_at=now() WHERE id=%s', (fid,))
    assert len(fact_history.read_history(pg_conn, org_id, owner, fid)) == 1
    correction = 'Beacon no longer depends on the Meridian API.'
    _message(pg_conn, org_id, correction)
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {'insights': [],
        'remember': [_remember('dep', _label(t, correction), statement=correction)]}), now=NOW+timedelta(days=1))
    pr.run_pass(pg_conn, org_id, llm_client=Model(lambda t: {'insights': [],
        'forget': [{'key': 'dep', 'reason': 'Superseded', 'evidence': [_label(t, correction)]}]}),
        force=True, now=NOW+timedelta(days=2))
    history = fact_history.read_history(pg_conn, org_id, owner, fid)
    assert [r['event'] for r in history] == ['created', 'changed', 'retired']
    assert history[0]['statement'] == DEP
    assert history[1]['statement'] == correction
    assert all(r['interpretation'] == 'inference' for r in history)


@pytest.mark.parametrize('change', ['revoked', 'edited', 'deleted', 'soft_deleted', 'membership'])
def test_history_rechecks_source_version_access_and_membership(pg_conn, org_id, portfolio, change):
    owner = _owner(pg_conn, org_id)
    mid, fid = _seed(pg_conn, org_id, portfolio[0])
    assert fact_history.read_history(pg_conn, org_id, owner, fid)
    if change == 'revoked':
        pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s", (mid,))
    elif change == 'edited':
        pg_conn.execute("UPDATE inbox_messages SET body='Different contents' WHERE id=%s", (mid,))
    elif change in ('deleted', 'soft_deleted'):
        if change == 'deleted':
            pg_conn.execute('DELETE FROM inbox_messages WHERE id=%s', (mid,))
        else:
            pg_conn.execute("UPDATE inbox_messages SET source_state='deleted' WHERE id=%s", (mid,))
        assert pg_conn.execute('SELECT count(*) AS n FROM portfolio_fact_revisions WHERE fact_id=%s', (fid,)).fetchone()['n'] == 0
    else:
        pg_conn.execute('DELETE FROM user_orgs WHERE org_id=%s AND user_id=%s', (org_id, owner))
    assert fact_history.read_history(pg_conn, org_id, owner, fid) == []


def test_private_revision_is_not_shared_with_an_owner(pg_conn, org_id, member_id):
    owner = _owner(pg_conn, org_id)
    mid = _message(pg_conn, org_id, DEP, owner=member_id)
    fid = pg_conn.execute("INSERT INTO portfolio_facts(org_id,audience,fact_key,kind,statement,evidence_refs) "
        "VALUES(%s,%s,'personal','other',%s,%s::jsonb) RETURNING id",
        (org_id, member_id, DEP, json.dumps([{'inbox_message_id': mid}]))).fetchone()['id']
    assert fact_history.read_history(pg_conn, org_id, owner, str(fid)) == []


def test_old_uncaptured_source_is_retrieved_past_recent_window(pg_conn, org_id, portfolio, monkeypatch):
    old = 'Vega requires a signed customer approval before launch.'
    mid = _message(pg_conn, org_id, old, portfolio[0])
    pg_conn.execute('UPDATE inbox_messages SET occurred_at=%s WHERE id=%s', (NOW-timedelta(days=700), mid))
    for i in range(30):
        _message(pg_conn, org_id, f'Warehouse inventory supplies batch {i}.')
    recent = _message(pg_conn, org_id, 'Vega launch approval is outstanding.', portfolio[0])
    pg_conn.execute('UPDATE inbox_messages SET occurred_at=%s WHERE id=%s', (NOW+timedelta(days=1000), recent))
    monkeypatch.setattr(pr, 'MAX_MESSAGES', 2)
    selected = pr._evidence(pg_conn, org_id, 'org')
    assert {r['body'] for r in selected} == {old, 'Vega launch approval is outstanding.'}
    assert pg_conn.execute('SELECT count(*) AS n FROM portfolio_facts WHERE org_id=%s', (org_id,)).fetchone()['n'] == 0
    pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s", (mid,))
    assert old not in [r['body'] for r in pr._evidence(pg_conn, org_id, 'org')]


def test_inaccessible_recent_candidates_do_not_starve_member_retrieval(pg_conn, org_id, monkeypatch):
    viewer = _owner(pg_conn, org_id)
    hidden_owner = pg_conn.execute("INSERT INTO users(email,password_hash) VALUES('hidden@example.com','x') RETURNING id").fetchone()['id']
    pg_conn.execute('INSERT INTO user_orgs(user_id,org_id) VALUES(%s,%s)', (hidden_owner, org_id))
    visible = _message(pg_conn, org_id, 'Customer approval still required.')
    pg_conn.execute('UPDATE inbox_messages SET occurred_at=%s WHERE id=%s', (NOW-timedelta(days=100), visible))
    for i in range(260):
        _message(pg_conn, org_id, f'Personal confidential message {i}', owner=str(hidden_owner))
    monkeypatch.setattr(pr, 'MAX_MESSAGES', 1)
    rows = pr._evidence(pg_conn, org_id, viewer)
    assert [str(r['id']) for r in rows] == [visible]


def test_revision_write_rolls_back_with_fact(pg_conn, org_id):
    mid = _message(pg_conn, org_id, DEP)
    class Abort(Exception):
        pass
    with pytest.raises(Abort):
        with pg_conn.transaction():
            fid = pg_conn.execute("INSERT INTO portfolio_facts(org_id,audience,fact_key,kind,statement,evidence_refs) "
                "VALUES(%s,'org','rollback','other',%s,%s::jsonb) RETURNING id",
                (org_id, DEP, json.dumps([{'inbox_message_id': mid}]))).fetchone()['id']
            raise Abort()
    assert pg_conn.execute('SELECT count(*) AS n FROM portfolio_fact_revisions WHERE fact_id=%s', (fid,)).fetchone()['n'] == 0


def test_mcp_history_is_readable_and_revocation_is_immediate(pg_conn, org_id, portfolio):
    from pmo_agents.mcp_server import get_fact_history
    owner = _owner(pg_conn, org_id)
    mid, _ = _seed(pg_conn, org_id, portfolio[0])
    report = get_fact_history(pg_conn, org_id, owner, 'dep')
    assert report['quoted_source_data']['revisions'][0]['statement'] == DEP
    assert 'historical inferences' in report['note']
    pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s", (mid,))
    assert get_fact_history(pg_conn, org_id, owner, 'dep')['quoted_source_data']['revisions'] == []


def test_upgrade_backfills_only_a_present_snapshot(pg_conn, org_id):
    # Recreate the pre-133 schema inside this test's rollback-only transaction.
    pg_conn.execute('DROP TRIGGER portfolio_fact_revision ON portfolio_facts')
    pg_conn.execute('DROP TRIGGER erase_fact_revisions ON inbox_messages')
    pg_conn.execute('DROP TRIGGER erase_deleted_fact_revisions ON inbox_messages')
    pg_conn.execute('DROP FUNCTION record_portfolio_fact_revision()')
    pg_conn.execute('DROP FUNCTION erase_portfolio_fact_revisions()')
    pg_conn.execute('DROP TABLE portfolio_fact_revisions')
    mid = _message(pg_conn, org_id, DEP)
    fid = pg_conn.execute("INSERT INTO portfolio_facts(org_id,audience,fact_key,kind,statement,evidence_refs) "
        "VALUES(%s,'org','legacy','dependency',%s,%s::jsonb) RETURNING id",
        (org_id, DEP, json.dumps([{'inbox_message_id': mid}]))).fetchone()['id']
    migration = Path(__file__).parents[1] / 'db/migrations/134_portfolio_fact_revisions.sql'
    pg_conn.execute(migration.read_text())
    owner = _owner(pg_conn, org_id)
    [revision] = fact_history.read_history(pg_conn, org_id, owner, str(fid))
    assert revision['event'] == 'snapshot' and revision['statement'] == DEP


def test_project_limited_member_cannot_read_other_project_history(pg_conn, org_id, portfolio, member_id):
    _, fid = _seed(pg_conn, org_id, portfolio[0])
    pg_conn.execute('UPDATE user_orgs SET can_access_portfolio=false,can_access_projects=true WHERE org_id=%s AND user_id=%s',
                    (org_id, member_id))
    assert fact_history.read_history(pg_conn, org_id, member_id, fid) == []
    other = str(pg_conn.execute("INSERT INTO orgs(name) VALUES('Other tenant') RETURNING id").fetchone()['id'])
    assert fact_history.read_history(pg_conn, other, member_id, fid) == []
