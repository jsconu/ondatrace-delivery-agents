"""Tests for the worker's command-line entry point (pmo_agents/worker/__main__.py)."""

import pytest

from pmo_agents.config import settings
from pmo_agents.worker import __main__ as worker_main
from pmo_agents.worker.runner import RunOutcome


def test_it_refuses_to_start_when_the_job_runs_table_is_missing(monkeypatch):
    """Starting anyway would fail every scope on every tick and flood Sentry. Production
    migrations are a manual step, so the worker names what is missing and stops."""
    monkeypatch.setattr(worker_main, "_schema_ready", lambda: False)

    assert worker_main.main(["--once"]) == 2


def test_once_runs_a_tick_and_exits_zero(monkeypatch):
    monkeypatch.setattr(worker_main, "_schema_ready", lambda: True)
    monkeypatch.setattr(settings, "worker_enabled", False)  # so the tick itself does nothing

    assert worker_main.main(["--once"]) == 0


def test_a_mode_is_required():
    with pytest.raises(SystemExit):
        worker_main.main([])


def test_the_tick_summary_counts_outcomes_by_status():
    outcomes = [RunOutcome("a", "1", "succeeded"), RunOutcome("a", "2", "succeeded"), RunOutcome("b", "1", "failed")]

    assert worker_main._summarize(outcomes) == "failed=1, succeeded=2"
    assert worker_main._summarize([]) == "nothing to do"


def test_dry_run_lists_what_is_due_and_writes_nothing(monkeypatch, capsys):
    monkeypatch.setattr(worker_main, "_schema_ready", lambda: True)

    def fake_tick(catalog, ctx, dry_run=False):
        if not dry_run:
            pytest.fail("a dry run must not run a real tick")
        return [RunOutcome("signal_scan", "org-1", "would_run"), RunOutcome("signal_scan", "org-2", "not_due")]

    monkeypatch.setattr(worker_main, "tick", fake_tick)

    assert worker_main.main(["--dry-run"]) == 0

    out = capsys.readouterr().out
    assert "would run signal_scan for org-1" in out
    assert "org-2" not in out  # only what would actually run is listed
    assert "dry run: not_due=1, would_run=1" in out
