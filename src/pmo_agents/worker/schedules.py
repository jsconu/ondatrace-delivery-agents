"""When a job is due. Every schedule answers one question: given the time now, when this scope's
job last started, and the scope's timezone, is it due?

Calendar schedules (daily, weekly, monthly) are evaluated in the scope's own timezone, so "daily at
08:00" means the org's morning. They fire at most once per boundary and never retroactively: a
scope that was disabled for a week is due ONCE when it comes back, not seven times. A scope that
has never run counts as due (there is no last run for the latest boundary to be after), so
enabling an org gets its first run at the next tick rather than at the next 08:00.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Callable, Protocol
from zoneinfo import ZoneInfo


class Schedule(Protocol):
    def is_due(self, now: datetime, last_started: datetime | None, tz: ZoneInfo) -> bool: ...


@dataclass(frozen=True)
class EveryInterval:
    """Due once `interval` has passed since the last run started. Timezone plays no part."""

    interval: timedelta

    def is_due(self, now: datetime, last_started: datetime | None, tz: ZoneInfo) -> bool:
        return last_started is None or now - last_started >= self.interval


# The longest gap between boundaries of any supported schedule is a month; two months of days is
# enough to always find the latest one.
_LOOKBACK_DAYS = 62


def _latest_boundary(now: datetime, tz: ZoneInfo, at: time, on_date: Callable[[date], bool]) -> datetime:
    """The most recent moment at or before `now` that is `at` (local wall-clock time) on a date
    where `on_date` holds. Built from local dates rather than by adding 24-hour blocks, so a
    daylight-saving change never shifts "08:00" to 07:00 or 09:00."""
    local_now = now.astimezone(tz)
    day = local_now.date()
    for _ in range(_LOOKBACK_DAYS):
        boundary = datetime.combine(day, at, tzinfo=tz)
        if on_date(day) and boundary <= local_now:
            return boundary
        day -= timedelta(days=1)
    raise ValueError("no schedule boundary within the lookback window")  # unreachable for these schedules


def _check_time(hour: int, minute: int) -> None:
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"invalid time of day {hour:02d}:{minute:02d}")


@dataclass(frozen=True)
class DailyAt:
    hour: int
    minute: int = 0

    def __post_init__(self):
        _check_time(self.hour, self.minute)

    def is_due(self, now: datetime, last_started: datetime | None, tz: ZoneInfo) -> bool:
        boundary = _latest_boundary(now, tz, time(self.hour, self.minute), lambda d: True)
        return last_started is None or boundary > last_started


@dataclass(frozen=True)
class WeeklyAt:
    weekday: int  # Monday is 0, as in datetime.weekday()
    hour: int
    minute: int = 0

    def __post_init__(self):
        if not 0 <= self.weekday <= 6:
            raise ValueError(f"invalid weekday {self.weekday}")
        _check_time(self.hour, self.minute)

    def is_due(self, now: datetime, last_started: datetime | None, tz: ZoneInfo) -> bool:
        boundary = _latest_boundary(now, tz, time(self.hour, self.minute), lambda d: d.weekday() == self.weekday)
        return last_started is None or boundary > last_started


@dataclass(frozen=True)
class MonthlyAt:
    day: int  # 1-28: every month has these, so the schedule never has to skip or clamp a month
    hour: int
    minute: int = 0

    def __post_init__(self):
        if not 1 <= self.day <= 28:
            raise ValueError(f"invalid day of month {self.day}; use 1-28")
        _check_time(self.hour, self.minute)

    def is_due(self, now: datetime, last_started: datetime | None, tz: ZoneInfo) -> bool:
        boundary = _latest_boundary(now, tz, time(self.hour, self.minute), lambda d: d.day == self.day)
        return last_started is None or boundary > last_started
