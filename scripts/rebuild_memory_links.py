"""Operator check/rebuild of identifier-only memory links. Default is read-only.

Repair briefly blocks decision writes and must be scheduled through normal release operations.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from pmo_agents.db import get_conn


def check(conn):
    return conn.execute('''WITH expected AS (
      SELECT DISTINCT d.org_id,k AS proposal_key,d.id AS decision_id
      FROM decision_records d CROSS JOIN LATERAL unnest(decision_proposal_keys(d.linked_change_proposal_ids)) k
    ), missing AS (SELECT * FROM expected EXCEPT SELECT * FROM decision_proposal_links),
    extra AS (SELECT * FROM decision_proposal_links EXCEPT SELECT * FROM expected)
    SELECT (SELECT count(*) FROM missing) AS missing,(SELECT count(*) FROM extra) AS extra''').fetchone()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repair',action='store_true')
    args=parser.parse_args()
    with get_conn() as conn:
        before=dict(check(conn))
        if args.repair:
            conn.execute('LOCK TABLE decision_records IN SHARE ROW EXCLUSIVE MODE')
            conn.execute('DELETE FROM decision_proposal_links')
            conn.execute('INSERT INTO decision_proposal_links(org_id,proposal_key,decision_id) '
                         'SELECT DISTINCT d.org_id,k,d.id FROM decision_records d '
                         'CROSS JOIN LATERAL unnest(decision_proposal_keys(d.linked_change_proposal_ids)) k')
        after=dict(check(conn)) if args.repair else before
    print(json.dumps({'before':before,'after':after,'repaired':args.repair}))
    if after['missing'] or after['extra']:
        raise SystemExit(1)


if __name__=='__main__':
    main()
