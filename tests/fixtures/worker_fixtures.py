"""Shared helpers for the background-worker tests (test_worker_runner.py, test_worker_jobs.py)."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timedelta, timezone

import pytest

T0 = datetime(2026, 9, 20, 12, 0, tzinfo=timezone.utc)


class Clock:
    """A controllable stand-in for the worker's clock."""

    def __init__(self, now: datetime = T0):
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> None:
        self.now += timedelta(**kwargs)


def factory(conn):
    """A connection_factory for tick() that hands back the shared test connection."""
    return lambda: nullcontext(conn)


@pytest.fixture(autouse=True)
def open_test_transaction(pg_conn):
    """A run's outer `with conn.transaction()` is a real commit when the connection is idle, and
    would leak rows into the shared test database. Opening a transaction first makes it a
    savepoint inside the fixture's rolled-back transaction -- as it already is for tests that
    insert an org before calling tick(), but not for the ones that do not. Import this into a test
    module (it is autouse) to get the protection."""
    pg_conn.execute("SELECT 1")
