"""Accounting invariants: attribution must never change requests, lose retries, or double bill."""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from pmo_agents.llm_client import CountingLLMClient, LLMTurnResult, for_limits, for_model, for_stage
from pmo_agents.llm_usage import cost_by_stage, estimated_cost_usd
from scripts.ai_cost_breakdown import saved_usage


class Fake:
    def __init__(self, *, model="main", limit=100, seen=None):
        self.model, self.limit = model, limit
        self.seen = seen if seen is not None else []

    def with_model(self, model):
        return Fake(model=model, limit=self.limit, seen=self.seen)

    def with_limits(self, limit, cache=False):
        return Fake(model=self.model, limit=limit, seen=self.seen)

    def send(self, system, messages, tools):
        self.seen.append((self.model, self.limit, system, messages, tools))
        if system == "fail":
            raise RuntimeError("provider unavailable")
        return LLMTurnResult(text="unchanged", tool_calls=[], stop_reason="end_turn", raw_content=[],
                             input_tokens=100, output_tokens=20, cache_read_tokens=1000,
                             cache_write_tokens=500, web_searches=1)


def test_stage_views_preserve_model_limits_requests_and_one_shared_ledger():
    fake = Fake()
    meter = CountingLLMClient(fake)
    classified = for_limits(for_model(for_stage(meter, "classification"), "light"), 400)
    reasoning = for_stage(for_limits(for_model(meter, "main"), 8192), "portfolio_reasoning")
    assert classified.send("system", [{"role": "user", "content": "x"}], []).text == "unchanged"
    reasoning.send("second", [], [])
    # An unlabelled call must remain in the partition even after stages are enabled.
    meter.send("third", [], [])
    usage = meter.usage
    for key in ("calls", "input_tokens", "output_tokens", "web_searches", "cache_read_tokens", "cache_write_tokens"):
        assert sum(row[key] for row in usage["by_stage"].values()) == usage[key]
    assert fake.seen == [("light", 400, "system", [{"role": "user", "content": "x"}], []),
                         ("main", 8192, "second", [], []), ("main", 100, "third", [], [])]
    assert {name: row["calls"] for name, row in usage["by_stage"].items()} == {
        "classification": 1, "portfolio_reasoning": 1, "unattributed": 1}
    assert sum(row["cost_usd"] for row in cost_by_stage(usage)) == pytest.approx(
        estimated_cost_usd(300, 60, 3))   # raw cache counts already priced in equivalent tokens


def test_concurrent_stages_failures_and_retries_reconcile_without_moving_other_calls():
    meter = CountingLLMClient(Fake())
    classification = meter.with_stage("classification")
    reasoning = meter.with_stage("portfolio_reasoning")

    def run(index):
        view = classification if index % 2 else reasoning
        with pytest.raises(RuntimeError, match="unavailable"):
            view.send("fail", [], [])
        view.send("retry", [], [])

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(run, range(100)))
    usage = meter.usage
    assert (usage["calls"], usage["input_tokens"], usage["output_tokens"]) == (200, 10000, 2000)
    for row in usage["by_stage"].values():
        assert (row["calls"], row["failed_calls"], row["input_tokens"]) == (100, 50, 5000)
        assert row["elapsed_ms"] >= 0
    usage["by_stage"]["classification"]["calls"] = 999
    assert meter.usage["by_stage"]["classification"]["calls"] == 100  # detached snapshot


def test_no_call_stage_is_zero_and_plain_clients_pass_through():
    fake = Fake()
    assert for_stage(fake, "classification") is fake
    meter = CountingLLMClient(fake)
    meter.with_stage("classification")
    assert meter.usage == {"calls": 0, "input_tokens": 0, "output_tokens": 0, "web_searches": 0, "by_stage": {}}
    assert cost_by_stage(meter.usage) == []
    for bad in ("", "source text", "User@example.com", "x" * 65):
        with pytest.raises(ValueError):
            meter.with_stage(bad)


def test_saved_report_reconciles_and_marks_legacy_checkpoint_usage_missing(tmp_path):
    meter = CountingLLMClient(Fake())
    meter.with_stage("classification").send("x", [], [])
    path = tmp_path / "results.jsonl"
    path.write_text(json.dumps({"llm_usage": meter.usage}) + "\n" + json.dumps({"cost_usd": 2.0}) + "\n")
    report = saved_usage(path)
    assert report["checkpoints_without_usage"] == 1
    assert report["usage"]["calls"] == 1
    broken = meter.usage
    broken["input_tokens"] += 1
    path.write_text(json.dumps({"llm_usage": broken}))
    with pytest.raises(ValueError, match="reconcile"):
        saved_usage(path)


def test_background_report_prices_only_this_org_window_and_keeps_legacy_unknowns(pg_conn, org_id):
    from pmo_agents.llm_usage import background_usage_by_stage, record_on_demand
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()["id"])
    meter = CountingLLMClient(Fake())
    meter.with_stage("classification").send("x", [], [])
    snapshots = [(org_id, "now()", meter.usage),
                 (org_id, "now()", {"calls": 1, "input_tokens": 50, "output_tokens": 5}),
                 (other, "now()", meter.usage),
                 (org_id, "now() - interval '40 days'", meter.usage)]
    for owner, when, usage in snapshots:
        pg_conn.execute("INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, result) "
                        f"VALUES ('signal_scan', %s, %s, 'succeeded', {when}, now(), %s::jsonb)",
                        (owner, owner, json.dumps({"llm": usage})))
    record_on_demand(pg_conn, org_id, 99999, 99999)
    rows = {r["stage"]: r for r in background_usage_by_stage(pg_conn, org_id)}
    assert rows["classification"]["calls"] == 1
    assert rows["classification"]["failed_calls"] == 0
    assert rows["unattributed"]["failed_calls"] is None
    assert sum(r["cost_usd"] for r in rows.values()) == pytest.approx(estimated_cost_usd(150, 25, 1))


def test_failed_worker_usage_survives_rollback_and_never_carries_into_next_scope(pg_conn, org_id, monkeypatch):
    from contextlib import nullcontext
    from datetime import datetime, timedelta, timezone
    from pmo_agents.worker.jobs import JobContext
    from pmo_agents.worker.runner import JobSpec, Scope, tick
    from pmo_agents.worker.schedules import EveryInterval
    from tests.fixtures.worker_fixtures import Clock
    from pmo_agents.llm_usage import usage_by_org

    monkeypatch.setattr("pmo_agents.worker.runner._report", lambda *args: None)
    context = JobContext(llm_client=Fake())
    before = pg_conn.execute("SELECT name FROM orgs WHERE id=%s", (org_id,)).fetchone()["name"]

    def run(conn, scope, ctx):
        meter = ctx.llm_meter().with_stage("classification")
        meter.send("ok", [], [])
        if scope.key == "bad":
            conn.execute("UPDATE orgs SET name='rolled back' WHERE id=%s", (org_id,))
            # Two independent meters must both survive a whole-job failure.
            ctx.llm_meter().with_stage("portfolio_reasoning").send("fail", [], [])
        return {"llm": meter.usage}

    job = JobSpec("stage_failure_test", EveryInterval(timedelta(minutes=1)),
                  lambda conn: [Scope("bad", org_id), Scope("good", org_id)], run)
    # Start from now, not the fixtures' fixed date: usage_by_org only counts the last 30 days, so a
    # fixed date ages out of the window and the ledger check fails on the calendar alone.
    tick([job], context, lambda: nullcontext(pg_conn), Clock(datetime.now(timezone.utc)))
    rows = {r["scope_key"]: r for r in pg_conn.execute(
        "SELECT scope_key,status,result FROM job_runs WHERE job_name='stage_failure_test'").fetchall()}
    assert rows["bad"]["status"] == "failed"
    failed = rows["bad"]["result"]["llm"]
    assert (failed["calls"], failed["input_tokens"]) == (2, 100)
    assert failed["by_stage"]["portfolio_reasoning"]["failed_calls"] == 1
    assert rows["good"]["result"]["llm"]["calls"] == 1
    assert pg_conn.execute("SELECT name FROM orgs WHERE id=%s", (org_id,)).fetchone()["name"] == before
    assert context._run_meters is None
    ledger = usage_by_org(pg_conn, org_id=org_id)[0]
    assert (ledger["background_calls"], ledger["input_tokens"]) == (3, 200)


def test_a_no_ai_job_run_does_not_construct_a_provider_client(monkeypatch):
    from pmo_agents.worker.jobs import JobContext
    monkeypatch.setattr("pmo_agents.worker.jobs.default_client", lambda: pytest.fail("no AI needed"))
    context = JobContext().for_job_run()
    assert context.failure_result() == {}
