"""Evening-prepared work retains its review day without repeating model calls."""
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
import json

import pytest

from pmo_agents import analysis_window
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from tests.test_execution_graph import project

TABLES = {'finding': 'portfolio_findings', 'proposal': 'state_change_proposals', 'decision': 'decision_records'}


def item(conn, org, pid, kind, created):
    if kind == 'finding':
        sql = "INSERT INTO portfolio_findings (org_id, affected_project_ids, finding_type, headline, explanation, created_at, first_observed_at) " \
              "VALUES (%s, %s::jsonb, 'shared_risk', 'Delivery review', 'Evidence', %s, %s) RETURNING id, today_review_on"
        args = (org, json.dumps([pid]), created, created)
    elif kind == 'proposal':
        sql = "INSERT INTO state_change_proposals (org_id, project_id, target_type, field_name, proposed_value, rationale, created_at) " \
              "VALUES (%s, %s, 'project', 'project_name', '\"New name\"', 'Evidence', %s) RETURNING id, today_review_on"
        args = (org, pid, created)
    else:
        sql = "INSERT INTO decision_records (org_id, project_id, decision_text, status, created_at) " \
              "VALUES (%s, %s, 'Choose the release date', 'proposed', %s) RETURNING id, today_review_on"
        args = (org, pid, created)
    return conn.execute(sql, args).fetchone()


def setup(conn, org, opened, *, mode='daily', kind='scheduled', at=time(17)):
    conn.execute("UPDATE orgs SET analysis_mode = %s, analysis_time = %s, timezone = 'America/Denver' WHERE id = %s",
                 (mode, at, org))
    return analysis_window.open_new(conn, org, kind, opened)


@pytest.mark.parametrize('kind', TABLES)
@pytest.mark.parametrize('evening', [datetime(2026, 3, 7, 17, tzinfo=ZoneInfo('America/Denver')),
                                     datetime(2026, 10, 8, 17, tzinfo=ZoneInfo('America/Denver')),
                                     datetime(2026, 10, 31, 17, tzinfo=ZoneInfo('America/Denver'))])
def test_evening_items_stay_current_the_next_morning_and_only_then_become_earlier(pg_conn, org_id, member_id, kind, evening):
    pid = project(pg_conn, org_id, 'Launch')
    window = setup(pg_conn, org_id, evening)
    row = item(pg_conn, org_id, pid, kind, evening + timedelta(minutes=15))
    next_day = evening.date() + timedelta(days=1)
    assert row['today_review_on'] == next_day
    analysis_window.close(pg_conn, window, evening + timedelta(minutes=30), 'finished')
    view = AttentionView(pg_conn, org_id, member_id)
    morning = datetime.combine(next_day, time(8), tzinfo=ZoneInfo('America/Denver'))
    result = view.day_sections(zone=ZoneInfo('America/Denver'), now=morning)
    assert str(row['id']) in {str(i['id']) for i in result['queue']}
    assert result['earlier_total'] == 0
    # A later re-observation or schedule change never changes the stored review day.
    if kind == 'finding':
        pg_conn.execute('UPDATE portfolio_findings SET last_observed_at = %s WHERE id = %s', (morning, row['id']))
    analysis_window.set_schedule(pg_conn, org_id, 'continuous', time(18))
    result = view.day_sections(zone=ZoneInfo('America/Denver'), now=morning + timedelta(days=1))
    assert result['earlier_total'] == 1 and result['earlier'][0]['day'] == next_day


@pytest.mark.parametrize('kind', TABLES)
@pytest.mark.parametrize('window_kind,mode,hour', [('refresh', 'daily', 18), ('scheduled', 'twice_daily', 7),
                                                  ('scheduled', 'continuous', 18)])
def test_manual_morning_and_continuous_items_keep_their_creation_day(pg_conn, org_id, kind, window_kind, mode, hour):
    pid = project(pg_conn, org_id, 'Launch')
    opened = datetime(2026, 10, 8, hour, tzinfo=ZoneInfo('America/Denver'))
    setup(pg_conn, org_id, opened, mode=mode, kind=window_kind)
    assert item(pg_conn, org_id, pid, kind, opened + timedelta(minutes=5))['today_review_on'] is None


def test_window_is_org_scoped_and_late_midnight_work_uses_its_opening_day(pg_conn, org_id):
    pid = project(pg_conn, org_id, 'Launch')
    opened = datetime(2026, 10, 8, 23, 30, tzinfo=ZoneInfo('America/Denver'))
    setup(pg_conn, org_id, opened, at=time(23, 30))
    after_midnight = item(pg_conn, org_id, pid, 'finding', opened + timedelta(hours=1))
    assert after_midnight['today_review_on'].isoformat() == '2026-10-09'
    # Stale windows cannot assign tomorrow to items arriving days later.
    assert item(pg_conn, org_id, pid, 'finding', opened + timedelta(days=3))['today_review_on'] is None
    # Historical rows imported during a batch are not new batch output.
    assert item(pg_conn, org_id, pid, 'finding', opened - timedelta(days=3))['today_review_on'] is None
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Another org') RETURNING id").fetchone()['id'])
    other_pid = project(pg_conn, other, 'Other launch')
    assert item(pg_conn, other, other_pid, 'finding', opened + timedelta(minutes=5))['today_review_on'] is None


def test_default_created_timestamp_can_precede_the_window_in_the_same_transaction(pg_conn, org_id):
    # now() is frozen at transaction start. The scheduled window opens later.
    opened = datetime.now(timezone.utc)
    pg_conn.execute("UPDATE orgs SET timezone = 'UTC', analysis_time = '00:00' WHERE id = %s", (org_id,))
    analysis_window.open_new(pg_conn, org_id, 'scheduled', opened)
    row = pg_conn.execute("INSERT INTO portfolio_findings (org_id, finding_type, headline, explanation) "
                          "VALUES (%s, 'shared_risk', 'New batch item', 'Evidence') RETURNING created_at, today_review_on", (org_id,)).fetchone()
    assert row['created_at'] < opened
    assert row['today_review_on'] == opened.date() + timedelta(days=1)
