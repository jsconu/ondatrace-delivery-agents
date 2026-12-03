"""Profile the real history reader against an earlier reader on a local test DB.

Requires a schema with all current migrations. Synthetic fixtures are rolled back.
No models or connectors are invoked. The baseline module must expose read(view, ...).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import statistics
import time
from uuid import uuid4
from zoneinfo import ZoneInfo

import psycopg
from psycopg.rows import dict_row

from pmo_agents.portfolio_intelligence.attention_history import read
from pmo_agents.portfolio_intelligence.attention_view import AttentionView


class Meter:
    """Count explicit execute/fetch requests, excluding transaction bookkeeping."""
    def __init__(self, conn):
        self.conn, self.calls = conn, 0

    def __getattr__(self, name):
        return getattr(self.conn, name)

    def execute(self, *args, **kwargs):
        self.calls += 1
        return self.conn.execute(*args, **kwargs)

    def cursor(self, *args, **kwargs):
        return Cursor(self, self.conn.cursor(*args, **kwargs))


class Cursor:
    def __init__(self, meter, cursor):
        self.meter, self.raw = meter, cursor

    def __enter__(self):
        self.raw.__enter__()
        return self

    def __exit__(self, *args):
        return self.raw.__exit__(*args)

    def execute(self, *args, **kwargs):
        self.meter.calls += 1
        return self.raw.execute(*args, **kwargs)

    def fetchmany(self, *args, **kwargs):
        self.meter.calls += 1
        return self.raw.fetchmany(*args, **kwargs)


def profile(conn, baseline, rows=2000, repeats=3):
    org = str(conn.execute("INSERT INTO orgs (name) VALUES ('History profiling fixture') RETURNING id").fetchone()['id'])
    user = str(conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'unused') RETURNING id",
                            (f'history-{uuid4().hex}@example.invalid',)).fetchone()['id'])
    conn.execute('INSERT INTO user_orgs (org_id, user_id, is_owner) VALUES (%s, %s, true)', (org, user))
    project = str(conn.execute("INSERT INTO projects (org_id, project_name) VALUES (%s, 'Long-lived delivery') RETURNING id", (org,)).fetchone()['id'])
    conn.execute("INSERT INTO portfolio_findings (org_id, finding_type, headline, explanation, affected_project_ids) "
                 "SELECT %s, 'shared_risk', 'Finding ' || n, 'Evidence', %s::jsonb FROM generate_series(1, %s) n",
                 (org, json.dumps([project]), rows))
    conn.execute("UPDATE portfolio_findings SET status = 'resolved' WHERE org_id = %s", (org,))
    result = {'rows': rows, 'page_size': 25, 'model_calls': 0,
              'note': 'Explicit execute/fetch requests; transaction bookkeeping excluded. Synthetic metadata without source refs; not production latency.'}
    expected = None
    for label, reader in [('before', baseline), ('after', read)]:
        timings, counts = [], []
        for _ in range(repeats):
            meter = Meter(conn)
            started = time.perf_counter()
            page = reader(AttentionView(meter, org, user), query='Finding', zone=ZoneInfo('UTC'))
            timings.append(time.perf_counter() - started)
            counts.append(meter.calls)
            ids = [r['id'] for r in page['items']]
            assert page['count'] == rows and len(ids) == min(rows, 25)
            if expected is None:
                expected = ids
            else:
                assert ids == expected, 'Readers returned different results'
        result[label] = {'median_seconds': round(statistics.median(timings), 4), 'requests': counts}
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline-history', required=True, type=Path)
    parser.add_argument('--test-database-url', default=os.environ.get('TEST_DATABASE_URL'))
    parser.add_argument('--rows', type=int, default=2000)
    parser.add_argument('--repeats', type=int, default=3)
    args = parser.parse_args()
    if not args.test_database_url or args.rows < 1 or args.repeats < 1:
        parser.error('Supply a local test database and positive row/repeat counts')
    spec = importlib.util.spec_from_file_location('baseline_history', args.baseline_history)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    conn = psycopg.connect(args.test_database_url, row_factory=dict_row, prepare_threshold=None)
    try:
        print(json.dumps(profile(conn, module.read, args.rows, args.repeats), indent=2))
    finally:
        conn.rollback()
        conn.close()
