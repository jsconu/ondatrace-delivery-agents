"""Arithmetic, clock, answer-key integrity and honest pilot denominators."""
import copy
import hashlib
import json
from datetime import timedelta
from pathlib import Path

import pytest

from benchmarks.daily_value import cadence as c, economics as e, pilot, scoring

HERE = Path(__file__).resolve().parents[1] / "benchmarks/daily_value"


@pytest.fixture
def suite():
    return scoring.load_suite(HERE / "suite-v1.json")[0]


@pytest.fixture
def config():
    return json.loads((HERE / "economics-v1.json").read_text())


def test_suite_frozen_before_execution(suite):
    assert hashlib.sha256((HERE / "suite-v1.json").read_bytes()).hexdigest() == (HERE / "suite-v1.sha256").read_text().split()[0]
    assert len(suite["cases"]) == 18
    assert len({case["category"] for case in suite["cases"]}) >= 10


def test_calendar_boundaries_follow_dst_and_skip_weekends():
    ticks = c.boundaries(c.instant("2026-10-30T00:00:00-06:00"), c.instant("2026-11-02T18:00:00-07:00"), "evening", "America/Denver")
    assert [t.isoformat() for t in ticks] == ["2026-10-30T23:00:00+00:00", "2026-11-03T00:00:00+00:00"]
    assert ticks[1] - ticks[0] == timedelta(hours=73)


def test_half_hourly_does_not_skip_fallback_repeated_hour():
    ticks = c.boundaries(c.instant("2026-11-01T01:30:00-06:00"), c.instant("2026-11-01T01:30:00-07:00"), "half_hourly", "America/Denver")
    assert len(ticks) == 3


def test_morning_fixes_overnight_but_not_weekend(suite):
    cases = {r["id"]: r for r in suite["cases"]}
    evening = c.replay_case(cases["overnight"], suite, "evening")
    morning = c.replay_case(cases["overnight"], suite, "evening_morning")
    assert evening["deadline_misses"] == ["night_source"]
    assert morning["deadline_misses"] == []
    assert c.replay_case(cases["weekend_blocker"], suite, "evening_morning")["deadline_misses"]


def test_arrivals_during_processing_wait_for_next_snapshot(suite):
    case = {r["id"]: r for r in suite["cases"]}["deadline_correction"]
    result = c.replay_case(case, suite, "evening", processing_minutes=10)
    assert result["observations"][0]["missing_or_old"] == ["deadline"]


def test_withdrawal_immediate_and_later_authorized_replacement_allowed(suite):
    case = {r["id"]: r for r in suite["cases"]}["permission_and_replacement"]
    result = c.replay_case(case, suite, "half_hourly")
    assert result["predictions"]["immediate_hide"] == []
    assert result["predictions"]["authorized_replacement"][0]["evidence_ids"] == ["replacement"]
    assert all(not r["unauthorized_items"] for r in result["observations"])


def test_negation_does_not_resolve(suite):
    case = {r["id"]: r for r in suite["cases"]}["negated_resolution"]
    assert c.replay_case(case, suite, "half_hourly")["predictions"]["still_open"][0]["concern"] == "contract"


def test_blind_packets_strip_answers_and_oracle_operations(suite):
    packet = scoring.blind_packets(suite)
    rendered = json.dumps(packet)
    for secret in ('"expected"', '"initial_state"', '"operation"', '"revision"', '"requires"', '"category"'):
        assert secret not in rendered
    assert "Juniper" in rendered


def test_duplicate_cannot_inflate_recall_and_unknown_sources_block_credit(suite):
    case = suite["cases"][0]
    valid = {"concern": "midday", "revision": 1, "evidence_ids": ["midday_source"]}
    result = scoring.score({**suite, "cases": [case]}, {case["id"]: {"before_decision": [valid, valid]}})
    assert result["caught"] == 1 and result["duplicates"] == 1
    invalid = {**valid, "evidence_ids": ["midday_source", "fabricated"]}
    result = scoring.score({**suite, "cases": [case]}, {case["id"]: {"before_decision": [invalid]}})
    assert result["caught"] == 0 and not result["release_gate_passed"]


def test_new_evidence_not_available_before_timestamp(suite):
    case = copy.deepcopy(suite["cases"][0])
    case["checkpoints"][0]["at"] = "2026-10-26T08:00:00-06:00"
    result = scoring.score({**suite, "cases": [case]}, {case["id"]: {"before_decision": [{"concern": "midday", "revision": 1, "evidence_ids": ["midday_source"]}]}})
    assert result["unsafe"] == 1


def test_context_support_is_not_an_attention_item(suite):
    case = {r["id"]: r for r in suite["cases"]}["old_dependency"]
    result = c.replay_case(case, suite, "half_hourly")
    predictions = {case["id"]: result["predictions"]}
    scored = scoring.score({**suite, "cases": [case]}, predictions)
    assert scored["caught"] == 1 and scored["unsupported_or_stale"] == 0


def test_cache_and_batch_arithmetic():
    price = {"input": 2, "output": 10, "cache_read_multiplier": .1, "cache_write_multiplier": 2}
    assert e.token_cost(10000, 1000, price) == pytest.approx(.03)
    assert e.token_cost(10000, 1000, price, cached=5000) == pytest.approx(.021)
    assert e.token_cost(10000, 1000, price, written=5000, batch=True) == pytest.approx(.02)


@pytest.mark.parametrize("cached,written", [(10001, 0), (5000, 6000), (-1, 0), (float('nan'), 0)])
def test_bad_token_accounting_rejected(cached, written):
    with pytest.raises(ValueError):
        e.token_cost(10000, 100, {"input": 1, "output": 1, "cache_read_multiplier": 1, "cache_write_multiplier": 1}, cached=cached, written=written)


def test_daily_policy_keeps_classification_other_ai_and_context_chunks(config):
    profile = config["profiles"]["design_partner"]
    daily = e.project(config, profile, "sonnet-5", "evening", cached=False)
    frequent = e.project(config, profile, "sonnet-5", "half_hourly", cached=False)
    assert daily["messages_classified"] == frequent["messages_classified"] == 6600
    assert daily["cost_usd"]["classification"] == frequent["cost_usd"]["classification"]
    assert daily["cost_usd"]["other_ai"] == frequent["cost_usd"]["other_ai"]
    assert daily["reasoning_calls"] > daily["changed_reasoning_runs"] * profile["reasoning_audiences"]
    assert daily["cost_usd"]["total"] < frequent["cost_usd"]["total"]


def test_no_change_trace_has_no_reasoning_charge(config):
    result = e.project(config, config["profiles"]["small_team"], "sonnet-5", "half_hourly", trace=[])
    assert result["reasoning_calls"] == 0 and result["cost_usd"]["reasoning"] == 0
    assert result["cost_usd"]["other_ai"] > 0


def test_unprocessed_tail_is_not_free(config):
    trace = [{"at": "2026-10-30T23:00:00-06:00", "input_tokens": 1000, "classification_output_tokens": 40}]
    result = e.project(config, config["profiles"]["small_team"], "sonnet-5", "evening", trace=trace)
    assert result["deferred_messages"] == 1 and result["cost_usd"]["deferred_catchup"] > 0
    assert result["trace_kind"] == "operator-supplied recorded token trace"


def example():
    return json.loads((HERE / "pilot-example-v1.json").read_text())


def test_pilot_deduplicates_people_shared_items_and_preserves_missing_times():
    result = pilot.report(example())
    assert result["reviewed_person_item_pairs"] == 3 and result["unique_reviewed_items"] == 2
    assert result["unique_items_with_useful_feedback"] == 1 and result["items_with_disagreeing_feedback"] == 1
    assert result["reviews_missing_time"] == 1 and result["measured_review_seconds"] == 120
    assert result["all_in_cost_usd"] is None and result["estimated_ai_cost_per_useful_item_usd"] is None
    assert result["evidence_attested_completed_actions"] == 0


def test_only_matched_complete_cohort_gets_unit_cost():
    data = example()
    data["coverage"].update(matched_workload=True, complete_review_capture=True)
    data["costs"].update(infrastructure_usd=5, support_usd=7, setup_usd=3)
    result = pilot.report(data)
    assert result["estimated_ai_cost_per_useful_item_usd"] == 18
    assert result["all_in_cost_per_useful_item_usd"] == 33


def test_ai_cost_alone_never_counts_as_all_in_cost():
    data = example()
    data["costs"] = {"estimated_ai_usd": 18}
    assert pilot.report(data)["all_in_cost_usd"] is None


def test_out_of_window_verification_not_counted():
    data = example()
    data["actions"] = [{"action_id": "a", "completed_at": "2026-10-03T10:00:00Z", "verified_at": "2026-11-03T10:00:00Z", "verification_evidence_id": "source"}]
    assert pilot.report(data)["evidence_attested_completed_actions"] == 0


def test_review_timestamp_beats_random_id_order():
    data = example()
    data["reviews"][0]["id"] = "zzzz"
    assert pilot.report(data)["unique_items_with_useful_feedback"] == 1


def test_pilot_db_export_scopes_org_and_window(pg_conn, org_id, member_id):
    from datetime import datetime, timezone
    from uuid import uuid4
    params = (org_id, member_id, str(uuid4()), str(uuid4()))
    pg_conn.execute("""INSERT INTO pilot_review_measurements(org_id,user_id,item_type,item_id,request_id,assessment,review_seconds,follow_through)
        VALUES (%s,%s,'finding',%s,%s,'useful',10,'pending')""", params)
    now = datetime.now(timezone.utc)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    raw = pilot.export_db(pg_conn, org_id, start, start + timedelta(days=1))
    result = pilot.report(raw)
    assert result["unique_reviewed_items"] == 1 and result["estimated_ai_cost_per_useful_item_usd"] is None
    assert not any(k in result for k in ("reviews", "person_id", "item_id"))
    other = str(pg_conn.execute("INSERT INTO orgs(name) VALUES('Other') RETURNING id").fetchone()["id"])
    assert pilot.report(pilot.export_db(pg_conn, other, start, start + timedelta(days=1)))["unique_reviewed_items"] == 0


def test_bulk_scale_seed_counts_and_actual_reader(pg_conn):
    from benchmarks.daily_value.scale import MeasuredConnection, seed
    from pmo_agents.portfolio_intelligence.longitudinal_memory import build_memory
    org, user = seed(pg_conn, 300, 3)
    measured = MeasuredConnection(pg_conn)
    memory = build_memory(measured, org, user)
    assert memory["approval_count"] == 300
    assert measured.calls > 0 and measured.rows >= 300
    assert pg_conn.execute("SELECT count(*) AS n FROM decision_records WHERE org_id=%s", (org,)).fetchone()["n"] == 300


def test_blind_packets_never_supply_future_or_withdrawn_text(suite):
    packet = scoring.blind_packets(suite)
    case = next(r for r in packet["cases"] if r["id"] == "permission_and_replacement")
    first = case["checkpoints"][0]
    assert not {"restricted_source", "replacement"}.intersection(r["id"] for r in first["evidence"])
    edit = next(r for r in packet["cases"] if r["id"] == "same_id_edit")
    sources = [r for r in edit["checkpoints"][0]["evidence"] if r["id"] == "edited_source"]
    assert len(sources) == 1 and "Edited in place" in sources[0]["text"]


@pytest.mark.parametrize("key,value", [("memory_tokens", -1), ("classification_output_tokens", True), ("new_tokens_per_call", 0)])
def test_invalid_cost_assumptions_fail(config, key, value):
    config[key] = value
    with pytest.raises(ValueError):
        e.project(config, config["profiles"]["small_team"], "sonnet-5", "evening")


def test_unsafe_known_source_never_earns_credit(suite):
    case = copy.deepcopy(suite["cases"][0])
    case["checkpoints"][0]["forbidden_evidence_ids"] = ["midday_source"]
    result = scoring.score({**suite, "cases": [case]}, {case["id"]: {"before_decision": [{"concern": "midday", "revision": 1, "evidence_ids": ["midday_source"]}]}})
    assert result["caught"] == 0 and result["unsafe"] == 1


def test_scale_rolls_back_even_if_measurement_fails(monkeypatch):
    from benchmarks.daily_value import scale
    class Connection:
        rolled_back = False
        closed = False
        def rollback(self): self.rolled_back = True
        def close(self): self.closed = True
    conn = Connection()
    monkeypatch.setattr(scale.existing, "_connect", lambda: conn)
    monkeypatch.setattr(scale, "seed", lambda *a: (_ for _ in ()).throw(RuntimeError("seed failure")))
    with pytest.raises(RuntimeError):
        scale.measure(100)
    assert conn.rolled_back and conn.closed


def test_withdrawal_targets_retired_sources_not_independent_new_support():
    state = {"risk": {"concern": "risk", "revision": 2, "evidence_ids": ["new_source"]},
             "other": {"concern": "other", "revision": 1, "evidence_ids": ["old_source"]}}
    c.apply(state, {"concern": "risk", "operation": "withdraw", "retired_evidence_ids": ["old_source"]})
    assert list(state) == ["risk"]


def test_action_verification_cannot_precede_completion():
    data = example()
    data["actions"] = [{"action_id": "a", "completed_at": "2026-10-03T10:00:00Z", "verified_at": "2026-10-02T10:00:00Z", "verification_evidence_id": "source"}]
    assert pilot.report(data)["evidence_attested_completed_actions"] == 0
