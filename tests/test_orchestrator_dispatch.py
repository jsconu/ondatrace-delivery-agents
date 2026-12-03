"""DB-backed, LLM-free tests for dispatch_specialist -- the entitlement-skip / failure-tolerance /
uniform-logging mechanism that makes the partial-pipeline-failure acceptance criterion provable.
"""

from __future__ import annotations

import pytest

from pmo_agents.entitlements import grant_entitlement
from pmo_agents.orchestrator_agent.agent import dispatch_specialist


def _fetch_log_rows(conn, org_id, event_type):
    rows = conn.execute(
        "SELECT * FROM orchestration_log WHERE org_id = %s AND event_type = %s ORDER BY created_at",
        (org_id, event_type),
    ).fetchall()
    return [dict(row) for row in rows]


def test_dispatch_specialist_skips_when_not_entitled(pg_conn, org_id):
    def _should_not_be_called(conn, org_id, **kwargs):
        raise AssertionError("fn should never be called when entitlement is missing")

    result = dispatch_specialist(
        pg_conn, org_id, "risk", _should_not_be_called, event_type="test_skip",
    )

    assert result["outcome"] == "skipped_not_entitled"
    assert result["data"] is None

    rows = _fetch_log_rows(pg_conn, org_id, "test_skip")
    assert len(rows) == 1
    assert rows[0]["routing_decision"]["outcome"] == "skipped_not_entitled"


def test_dispatch_specialist_catches_specialist_exception_without_propagating(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "risk")

    def _boom(conn, org_id, **kwargs):
        raise ValueError("boom")

    result = dispatch_specialist(pg_conn, org_id, "risk", _boom, event_type="test_fail")

    assert result["outcome"] == "failed"
    assert "boom" in result["detail"]

    rows = _fetch_log_rows(pg_conn, org_id, "test_fail")
    assert len(rows) == 1
    assert rows[0]["routing_decision"]["outcome"] == "failed"


def test_dispatch_specialist_success_path_logs_and_returns_data(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "risk")

    def _fn(conn, org_id, extra=None, **kwargs):
        return {"echo": extra}

    result = dispatch_specialist(pg_conn, org_id, "risk", _fn, event_type="test_success", extra="hi")

    assert result["outcome"] == "dispatched"
    assert result["data"] == {"echo": "hi"}

    rows = _fetch_log_rows(pg_conn, org_id, "test_success")
    assert len(rows) == 1
    assert rows[0]["routing_decision"]["outcome"] == "dispatched"


def test_dispatch_specialist_context_is_merged_into_log_row(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "risk")

    def _fn(conn, org_id, **kwargs):
        return {}

    dispatch_specialist(
        pg_conn, org_id, "risk", _fn, event_type="test_context",
        context={"project_id": "p123", "step": "risk"},
    )

    rows = _fetch_log_rows(pg_conn, org_id, "test_context")
    assert rows[0]["routing_decision"]["project_id"] == "p123"
    assert rows[0]["routing_decision"]["step"] == "risk"


def test_dispatch_specialist_survives_a_database_error_inside_the_specialist(pg_conn, org_id):
    """A failed SQL statement normally leaves the whole transaction unusable, which would make the
    failure log_decision writes right after fail too -- and, in a scheduled cycle, break every
    later step for every later project on the same connection."""
    grant_entitlement(pg_conn, org_id, "risk")

    def _bad_sql(conn, org_id, **kwargs):
        conn.execute("SELECT * FROM a_table_that_does_not_exist")

    result = dispatch_specialist(pg_conn, org_id, "risk", _bad_sql, event_type="test_db_error")

    assert result["outcome"] == "failed"
    rows = _fetch_log_rows(pg_conn, org_id, "test_db_error")
    assert [r["routing_decision"]["outcome"] for r in rows] == ["failed"]
    # and the connection is still usable for the next step
    assert pg_conn.execute("SELECT 1 AS ok").fetchone()["ok"] == 1


def test_dispatch_specialist_reports_a_swallowed_failure_to_sentry(pg_conn, org_id, monkeypatch):
    """The exception is caught (the isolation guarantee), so nothing reaches Sentry's uncaught-
    exception hook -- without an explicit report, an unattended agent failure is invisible."""
    reported = []
    monkeypatch.setattr("sentry_sdk.capture_exception", lambda exc: reported.append(exc))
    grant_entitlement(pg_conn, org_id, "risk")

    def _boom(conn, org_id, **kwargs):
        raise RuntimeError("agent exploded")

    dispatch_specialist(pg_conn, org_id, "risk", _boom, event_type="test_report", context={"project_id": "p1"})

    assert [str(exc) for exc in reported] == ["agent exploded"]
