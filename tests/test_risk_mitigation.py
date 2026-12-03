import pytest

from pmo_agents.risk_agent.tools import (
    fetch_mitigation_history,
    set_issue_mitigation,
    set_risk_mitigation,
    upsert_issue_from_candidate,
    upsert_risk_from_candidate,
)
from tests.test_execution_graph import project


def _risk(conn, pid):
    return str(conn.execute(
        """INSERT INTO risk_register
           (project_id, risk_key, risk_description, category, severity, first_detected_date, still_open)
           VALUES (%s, 'r1', 'Launch could slip', 'schedule', 'high', CURRENT_DATE, true)
           RETURNING id""",
        (pid,),
    ).fetchone()['id'])


def _issue(conn, pid):
    return str(conn.execute(
        """INSERT INTO issue_log
           (project_id, issue_key, issue_description, category, severity, first_detected_date, status)
           VALUES (%s, 'i1', 'Vendor delivery is late', 'vendor', 'high', CURRENT_DATE, 'open')
           RETURNING id""",
        (pid,),
    ).fetchone()['id'])


def test_risk_mitigation_is_human_owned_append_only_and_survives_detector_refresh(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Launch')
    rid = _risk(pg_conn, pid)

    result = set_risk_mitigation(
        pg_conn, pid, rid, owner='Jordan', plan='Add a fallback launch path',
        status='in_progress', changed_by='pm@example.com',
    )
    assert result['updated']
    first = pg_conn.execute('SELECT * FROM risk_register WHERE id = %s', (rid,)).fetchone()
    assert first['mitigation_owner'] == 'Jordan'
    assert first['mitigation_plan'] == 'Add a fallback launch path'
    assert first['mitigation_status'] == 'in_progress'

    candidate = {
        'risk_description': 'Launch could slip further',
        'category': 'schedule',
        'severity': 'critical',
        'evidence': [],
        'customer_facing': True,
    }
    upsert_risk_from_candidate(pg_conn, pid, 'r1', candidate, 'Review schedule')
    refreshed = pg_conn.execute('SELECT * FROM risk_register WHERE id = %s', (rid,)).fetchone()
    assert refreshed['risk_description'] == 'Launch could slip further'
    assert refreshed['mitigation_owner'] == 'Jordan'
    assert refreshed['mitigation_plan'] == 'Add a fallback launch path'
    assert refreshed['mitigation_status'] == 'in_progress'

    set_risk_mitigation(
        pg_conn, pid, rid, owner='Jordan', plan='Fallback path validated',
        status='complete', changed_by='pm@example.com',
    )
    history = fetch_mitigation_history(pg_conn, pid, 'risk', rid)
    assert [row['mitigation_status'] for row in history] == ['complete', 'in_progress']
    assert all(row['changed_by'] == 'pm@example.com' for row in history)


def test_issue_mitigation_survives_issue_refresh_and_requires_plan_once_started(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Implementation')
    iid = _issue(pg_conn, pid)

    with pytest.raises(ValueError, match='plan'):
        set_issue_mitigation(
            pg_conn, pid, iid, owner='Pat', plan='', status='planned', changed_by='pm@example.com'
        )

    set_issue_mitigation(
        pg_conn, pid, iid, owner='Pat', plan='Escalate vendor and use backup feed',
        status='blocked', changed_by='pm@example.com',
    )
    candidate = {
        'risk_description': 'Vendor delivery remains late',
        'category': 'vendor',
        'severity': 'high',
        'evidence': [],
        'customer_facing': False,
    }
    upsert_issue_from_candidate(pg_conn, pid, 'i1', candidate, 'Escalate')
    row = pg_conn.execute('SELECT * FROM issue_log WHERE id = %s', (iid,)).fetchone()
    assert row['mitigation_owner'] == 'Pat'
    assert row['mitigation_status'] == 'blocked'
    assert row['mitigation_plan'] == 'Escalate vendor and use backup feed'
    assert len(fetch_mitigation_history(pg_conn, pid, 'issue', iid)) == 1


def test_not_planned_can_clear_plan_but_still_records_history(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Internal')
    rid = _risk(pg_conn, pid)
    set_risk_mitigation(
        pg_conn, pid, rid, owner=None, plan=None, status='not_planned', changed_by='pm@example.com'
    )
    row = pg_conn.execute('SELECT * FROM risk_register WHERE id = %s', (rid,)).fetchone()
    assert row['mitigation_plan'] is None and row['mitigation_owner'] is None
    assert len(fetch_mitigation_history(pg_conn, pid, 'risk', rid)) == 1
