"""Returned batch failures must not masquerade as successful worker runs."""

from contextlib import nullcontext
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace

import pytest

from pmo_agents.worker import runner
from pmo_agents.worker.schedules import EveryInterval


def test_authentication_errors_produce_a_safe_run_error():
    error = runner.batch_result_error({"errors": {"message": "AI authentication failed (HTTP 401)."}})
    assert "ANTHROPIC_API_KEY" in error


def test_only_expected_budget_pauses_are_ignored():
    assert runner.batch_result_error({"errors": {}}) is None
    assert runner.batch_result_error({"errors": {"m1": "budget reached"}, "ai_pause": "budget reached"}) is None
    assert runner.batch_result_error({"errors": {"m1": "budget reached", "m2": "provider failed"},
                                     "ai_pause": "budget reached"}) is not None


@pytest.mark.parametrize("errors,status", [({}, "succeeded"), ({"m1": "provider failed"}, "failed")])
def test_returned_errors_are_recorded_with_partial_results(monkeypatch, errors, status):
    events = []

    class Transaction:
        def __enter__(self):
            return self

        def __exit__(self, kind, value, trace):
            events.append("rollback" if kind else "commit")

    conn = SimpleNamespace(transaction=Transaction, execute=lambda *args: None)
    now = datetime(2026, 10, 7, tzinfo=timezone.utc)
    result = {"messages_scanned": 1, "errors": errors, "llm": {"calls": 2, "input_tokens": 120}}
    records = []
    monkeypatch.setattr(runner, "_try_lock", lambda *args: True)
    monkeypatch.setattr(runner, "_is_due", lambda *args: True)
    monkeypatch.setattr(runner, "_record_run", lambda *args, **kwargs: records.append((args[3], kwargs)))
    monkeypatch.setattr(runner, "_report", lambda *args: None)
    spec = runner.JobSpec("signal_scan", EveryInterval(timedelta(minutes=30)), lambda conn: [],
                          lambda *args: result, result_error=runner.batch_result_error)
    out = runner._run_scope(spec, runner.Scope("org"), None, lambda: nullcontext(conn), lambda: now)

    assert out.status == status
    assert records[0][0] == status
    assert records[0][1]["result"] == result
    assert events == ["commit", "commit"]
