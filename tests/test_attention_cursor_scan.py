from contextlib import closing

import pytest

from pmo_agents.portfolio_intelligence import attention
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.source_access import set_message_access
from tests.test_attention_streaming import findings
from tests.test_execution_graph import project, task
from tests.test_semantic_claims import message


def seed(conn, org, pid, kind, amount):
    if kind == 'finding':
        rows = findings(conn, org, pid, amount)
        return 'portfolio_findings', 'dismissed', {str(r['id']) for r in rows}
    if kind == 'proposal':
        tid = task(conn, pid, 'Delivery')
        rows = conn.execute('INSERT INTO state_change_proposals '
            '(org_id, project_id, target_type, target_id, field_name, proposed_value, rationale) '
            "SELECT %s, %s, 'task', %s, 'owner', to_jsonb('Owner ' || i), 'Evidence' "
            'FROM generate_series(1, %s) AS i RETURNING id', (org, pid, tid, amount)).fetchall()
        return 'state_change_proposals', 'rejected', {str(r['id']) for r in rows}
    rows = conn.execute('INSERT INTO decision_records (org_id, project_id, decision_text, status) '
        "SELECT %s, %s, 'Decision ' || i, 'proposed' FROM generate_series(1, %s) AS i RETURNING id",
        (org, pid, amount)).fetchall()
    return 'decision_records', 'withdrawn', {str(r['id']) for r in rows}


def open_cursors(conn):
    return conn.execute("SELECT name FROM pg_cursors WHERE name LIKE 'attention_%'").fetchall()


@pytest.mark.parametrize('kind', ['finding', 'proposal', 'decision'])
def test_reviewing_earlier_rows_during_enumeration_never_skips_later_candidates(pg_conn, org_id, kind):
    pid = project(pg_conn, org_id, 'Launch')
    table, status, expected = seed(pg_conn, org_id, pid, kind, 120)
    pages = []
    def keep(keys):
        pages.append(keys)
        if len(pages) == 1:
            # Simulate reviews while a scan is in progress. OFFSET 50 would now skip
            # the following fifty rows because the earlier rows left the open result set.
            pg_conn.execute(f'UPDATE {table} SET status = %s WHERE id = ANY(%s::uuid[])',
                            (status, [key[1] for key in keys]))
        return set(keys)
    items = [item for batch in attention.iter_queue_batches(pg_conn, org_id, keep) for item in batch]
    assert {str(item['id']) for item in items} == expected and len(items) == 120
    assert [len(page) for page in pages] == [50, 50, 20]
    assert pg_conn.execute(f'SELECT count(*) AS n FROM {table} WHERE status = %s AND org_id = %s',
                           (status, org_id)).fetchone()['n'] == 50
    assert open_cursors(pg_conn) == []  # cursor completion never rolls back those reviews


def test_source_revocation_is_rechecked_for_later_cursor_batches(pg_conn, org_id, member_id):
    pid = project(pg_conn, org_id, 'Launch')
    mid = message(pg_conn, org_id, 'Personal evidence', member_id)
    shared = {str(r['id']) for r in findings(pg_conn, org_id, pid, 50, severity='critical')}
    findings(pg_conn, org_id, pid, 70, refs=[{'message_id': mid}], severity='low')
    view = AttentionView(pg_conn, org_id, member_id)
    original = view._visible
    calls = []
    def visible(keys):
        if keys:
            calls.append(keys)
            if len(calls) == 1:
                set_message_access(pg_conn, org_id, mid, actor_user_id=member_id, mode='revoked')
        return original(keys)
    view._visible = visible
    result = view.queue(limit=200)
    assert {str(item['id']) for item in result} == shared
    assert [len(page) for page in calls] == [50, 50, 20]
    assert view._private == set() and open_cursors(pg_conn) == []


@pytest.mark.parametrize('exit_kind', ['limit', 'explicit_close', 'permission_error', 'database_error'])
def test_database_cursors_close_on_partial_consumption_and_errors_without_rolling_back_caller_writes(
    pg_conn, org_id, exit_kind,
):
    pid = project(pg_conn, org_id, 'Launch')
    findings(pg_conn, org_id, pid, 120)
    keep = lambda keys: set(keys)
    if exit_kind == 'limit':
        assert len(attention.build_queue(pg_conn, org_id, 1, keep)) == 1
    elif exit_kind == 'explicit_close':
        with closing(attention.iter_queue_batches(pg_conn, org_id, keep)) as batches:
            assert len(next(batches)) == 50
            pg_conn.execute("UPDATE projects SET project_name = 'Caller edit' WHERE id = %s", (pid,))
        assert pg_conn.execute('SELECT project_name FROM projects WHERE id = %s', (pid,)).fetchone()['project_name'] == 'Caller edit'
    elif exit_kind == 'permission_error':
        def broken(keys):
            raise RuntimeError('Permission check failed')
        with pytest.raises(RuntimeError, match='Permission check failed'):
            list(attention.iter_queue_batches(pg_conn, org_id, broken))
    else:
        from psycopg.errors import UndefinedTable
        def broken(keys):
            pg_conn.execute('SELECT * FROM attention_missing_source_table')
        with pytest.raises(UndefinedTable), pg_conn.transaction():
            list(attention.iter_queue_batches(pg_conn, org_id, broken))
    assert open_cursors(pg_conn) == []
    assert pg_conn.execute('SELECT count(*) AS n FROM portfolio_findings WHERE org_id = %s', (org_id,)).fetchone()['n'] == 120


def test_large_scan_uses_bounded_fetches_without_repeating_ordered_candidate_queries(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Launch')
    findings(pg_conn, org_id, pid, 10000)
    statements, fetches, checks = [], [], []
    class Cursor:
        def __init__(self, cursor): self.cursor = cursor
        def __enter__(self):
            self.cursor.__enter__()
            return self
        def __exit__(self, *args): return self.cursor.__exit__(*args)
        def execute(self, sql, params):
            statements.append(sql)
            return self.cursor.execute(sql, params)
        def fetchmany(self, size):
            rows = self.cursor.fetchmany(size)
            fetches.append(len(rows))
            return rows
    class Conn:
        def __getattr__(self, name): return getattr(pg_conn, name)
        def cursor(self, **kwargs): return Cursor(pg_conn.cursor(**kwargs))
    def keep(keys):
        checks.append(len(keys))
        return set()  # forbidden candidates still get batched access checks, never descriptions
    assert list(attention.iter_queue_batches(Conn(), org_id, keep)) == []
    assert sum(checks) == 10000 and max(checks) == max(fetches) == 50
    assert len(statements) == 3 and all('OFFSET' not in sql.upper() for sql in statements)
    assert open_cursors(pg_conn) == []
