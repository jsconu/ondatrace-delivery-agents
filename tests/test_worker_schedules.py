"""Tests for the worker's schedules (pmo_agents/worker/schedules.py): pure functions of the time
now, the last run, and a timezone, so no database is involved.

Dates used: 2026-09-20 is a Sunday, so 2026-09-21 is a Monday.
"""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from pmo_agents.worker.schedules import DailyAt, EveryInterval, MonthlyAt, WeeklyAt

UTC = ZoneInfo("UTC")
DENVER = ZoneInfo("America/Denver")


def _utc(year, month, day, hour=0, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


def test_every_interval_is_due_once_the_interval_has_passed():
    schedule = EveryInterval(timedelta(minutes=15))
    last = _utc(2026, 9, 20, 12, 0)

    assert schedule.is_due(_utc(2026, 9, 20, 12, 14), last, UTC) is False
    assert schedule.is_due(_utc(2026, 9, 20, 12, 15), last, UTC) is True


def test_a_scope_that_has_never_run_is_due():
    """Enabling an org should not make it wait for the next 08:00 to get its first run."""
    for schedule in (EveryInterval(timedelta(hours=1)), DailyAt(8), WeeklyAt(0, 8), MonthlyAt(1, 8)):
        assert schedule.is_due(_utc(2026, 9, 20, 3, 0), None, UTC) is True


def test_daily_is_due_once_per_boundary():
    schedule = DailyAt(8)
    ran_this_morning = _utc(2026, 9, 20, 8, 0, )

    assert schedule.is_due(_utc(2026, 9, 20, 23, 59), ran_this_morning, UTC) is False
    assert schedule.is_due(_utc(2026, 9, 21, 7, 59), ran_this_morning, UTC) is False
    assert schedule.is_due(_utc(2026, 9, 21, 8, 0), ran_this_morning, UTC) is True


def test_a_run_that_started_just_after_the_boundary_still_counts_for_it():
    schedule = DailyAt(8)
    ran_a_little_late = _utc(2026, 9, 20, 8, 0) + timedelta(seconds=45)

    assert schedule.is_due(_utc(2026, 9, 20, 9, 0), ran_a_little_late, UTC) is False


def test_missed_days_are_not_replayed():
    """A scope that sat disabled for a week is due ONCE when it returns, and is then not due again
    until the next boundary -- never seven catch-up runs."""
    schedule = DailyAt(8)
    last_ran_a_week_ago = _utc(2026, 9, 13, 8, 0)
    now = _utc(2026, 9, 20, 10, 0)

    assert schedule.is_due(now, last_ran_a_week_ago, UTC) is True
    assert schedule.is_due(now + timedelta(hours=1), now, UTC) is False


def test_daily_is_evaluated_in_the_scopes_timezone():
    """08:00 in Denver (MDT, UTC-6 in September) is 14:00 UTC."""
    schedule = DailyAt(8)
    last = _utc(2026, 9, 19, 14, 0)  # yesterday's 08:00 Denver

    assert schedule.is_due(_utc(2026, 9, 20, 13, 59), last, DENVER) is False
    assert schedule.is_due(_utc(2026, 9, 20, 14, 0), last, DENVER) is True


def test_daily_stays_at_local_eight_across_the_spring_forward_change():
    """Clocks in Denver jump forward on 2026-03-08. Adding 24 hours to the last boundary would land
    on 09:00 local that day; the boundary must stay at 08:00 local, which is 14:00 UTC after the
    change (MDT) but was 15:00 UTC before it (MST)."""
    schedule = DailyAt(8)
    last = _utc(2026, 3, 7, 15, 0)  # 08:00 MST on the 7th

    assert schedule.is_due(_utc(2026, 3, 8, 13, 59), last, DENVER) is False
    assert schedule.is_due(_utc(2026, 3, 8, 14, 0), last, DENVER) is True


def test_daily_stays_at_local_eight_across_the_fall_back_change():
    """Clocks in Denver fall back on 2026-11-01: 08:00 is 14:00 UTC before (MDT), 15:00 UTC after (MST)."""
    schedule = DailyAt(8)
    last = _utc(2026, 10, 31, 14, 0)  # 08:00 MDT on the 31st

    assert schedule.is_due(_utc(2026, 11, 1, 14, 59), last, DENVER) is False
    assert schedule.is_due(_utc(2026, 11, 1, 15, 0), last, DENVER) is True


def test_weekly_fires_on_its_weekday_only():
    monday_8am = WeeklyAt(0, 8)
    last_monday = _utc(2026, 9, 14, 8, 0)

    assert monday_8am.is_due(_utc(2026, 9, 20, 23, 0), last_monday, UTC) is False  # Sunday
    assert monday_8am.is_due(_utc(2026, 9, 21, 7, 59), last_monday, UTC) is False
    assert monday_8am.is_due(_utc(2026, 9, 21, 8, 0), last_monday, UTC) is True


def test_monthly_fires_on_its_day_and_skipped_months_are_not_replayed():
    first_at_8 = MonthlyAt(1, 8)
    last = _utc(2026, 9, 1, 8, 0)

    assert first_at_8.is_due(_utc(2026, 9, 30, 23, 0), last, UTC) is False
    assert first_at_8.is_due(_utc(2026, 10, 1, 8, 0), last, UTC) is True

    long_ago = _utc(2026, 6, 1, 8, 0)  # three months missed: due once, for the latest boundary
    assert first_at_8.is_due(_utc(2026, 10, 15, 0, 0), long_ago, UTC) is True
    assert first_at_8.is_due(_utc(2026, 10, 16, 0, 0), _utc(2026, 10, 15, 0, 0), UTC) is False


def test_invalid_schedules_are_rejected_when_built():
    with pytest.raises(ValueError):
        DailyAt(24)
    with pytest.raises(ValueError):
        DailyAt(8, 60)
    with pytest.raises(ValueError):
        WeeklyAt(7, 8)
    with pytest.raises(ValueError):
        MonthlyAt(29, 8)  # not every month has a 29th
    with pytest.raises(ValueError):
        MonthlyAt(0, 8)
