"""The pilot's time check (pmo_agents/pilot_time.py): baseline, week 4, week 8, and net time saved that
counts Ondatrace's own time against it."""

from datetime import datetime, timedelta, timezone

import pytest

from pmo_agents import pilot_report, pilot_time


def _person(conn, org_id, email, role):
    uid = str(conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)).fetchone()["id"])
    conn.execute("INSERT INTO user_orgs (user_id, org_id, work_role) VALUES (%s, %s, %s)", (uid, org_id, role))
    return uid


@pytest.fixture()
def pilot_org(pg_conn, org_id):
    pg_conn.execute("UPDATE orgs SET is_pilot = true WHERE id = %s", (org_id,))
    return org_id


def test_the_baseline_is_due_at_once_then_weeks_4_and_8(pg_conn, pilot_org):
    pm = _person(pg_conn, pilot_org, "pm@acme.com", "project_manager")
    assert pilot_time.due(pg_conn, pilot_org, pm) == "baseline"
    pilot_time.save(pg_conn, pilot_org, pm, "baseline", {"chasing": 3})
    now = datetime.now(timezone.utc)
    assert pilot_time.due(pg_conn, pilot_org, pm, now) is None
    assert pilot_time.due(pg_conn, pilot_org, pm, now + timedelta(days=29)) == "week4"
    pilot_time.save(pg_conn, pilot_org, pm, "week4", {})
    assert pilot_time.due(pg_conn, pilot_org, pm, now + timedelta(days=40)) is None
    assert pilot_time.due(pg_conn, pilot_org, pm, now + timedelta(days=57)) == "week8"


def test_nothing_is_asked_outside_a_pilot(pg_conn, org_id):
    pg_conn.execute("UPDATE orgs SET is_pilot = false WHERE id = %s", (org_id,))
    assert pilot_time.due(pg_conn, org_id, _person(pg_conn, org_id, "x@acme.com", None)) is None


def test_blank_means_rather_not_say_and_bad_numbers_are_refused():
    assert pilot_time.parse("baseline", {"chasing": "2.5", "writing": ""}, leader=False) == {"chasing": 2.5}
    with pytest.raises(ValueError):
        pilot_time.parse("baseline", {"chasing": "lots"}, leader=False)
    with pytest.raises(ValueError):
        pilot_time.parse("baseline", {"meetings": "200"}, leader=False)
    assert "stopped_chasing" in {q["key"] for q in pilot_time.questions("week4", leader=True)}
    assert "stopped_chasing" not in {q["key"] for q in pilot_time.questions("week4", leader=False)}


def test_net_saving_counts_ondatrace_time_against_it(pg_conn, pilot_org):
    lead = _person(pg_conn, pilot_org, "lead@acme.com", "leader")
    pm = _person(pg_conn, pilot_org, "pm@acme.com", "project_manager")
    pilot_time.save(pg_conn, pilot_org, lead, "baseline", {"chasing": 4, "meetings": 3})
    pilot_time.save(pg_conn, pilot_org, lead, "week4", {"chasing": 1, "meetings": 2, "reviewing": 1, "fixing": 0.5,
                                                        "setup_total": 2, "stopped_chasing": "partly"})
    pilot_time.save(pg_conn, pilot_org, pm, "baseline", {"writing": 2})   # no later check yet
    summary = pilot_time.summary(pg_conn, pilot_org)
    leader_row = next(p for p in summary["people"] if p["email"] == "lead@acme.com")
    assert leader_row["net_saved_per_week"] == 2.5   # 7 before; 3 now plus 1.5 on Ondatrace itself
    assert summary["compared"] == 1 and summary["net_saved_per_week"] == 2.5

    report = pilot_report.weekly(pg_conn, pilot_org)["time"]
    assert report["net_saved_per_week"] == 2.5 and report["baseline_answered"] == 2
    assert report["by_role"]["leader"]["average_net_saved_per_week"] == 2.5
    assert report["leaders_stopped_chasing"] == {"partly": 1} and report["setup_hours_total"] == 2
    text = pilot_report.as_markdown(pilot_report.weekly(pg_conn, pilot_org))
    assert "Net hours saved a week" in text and "lead@acme.com" not in text   # never names anyone
