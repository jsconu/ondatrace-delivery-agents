"""The long-horizon suite and its offline evaluation (no model calls)."""

import importlib.util
from pathlib import Path

from scripts import comparison_harness as h
from scripts import longterm_eval as e

ROOT = Path(__file__).resolve().parents[1]


def _generate(**kw):
    spec = importlib.util.spec_from_file_location("gen", ROOT / "benchmarks/longterm/generate.py")
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    return gen.generate(**kw)


def test_the_generated_suite_is_a_valid_harness_suite_and_deterministic(tmp_path):
    suite = _generate(days=120, every=10, per_day=3, seed=1)
    assert suite == _generate(days=120, every=10, per_day=3, seed=1)
    path = tmp_path / "s.json"
    import json
    path.write_text(json.dumps(suite))
    loaded, _ = h.load_suite(path)
    packets = list(h.packets(loaded))
    assert len(packets) == 12
    day70 = next(p for p in packets if p["checkpoint_id"].endswith("day070"))
    texts = " ".join(x["text"] for x in day70["evidence"])
    assert "Meridian billing API is now expected Dec 10" in texts and "Beacon's Dec 1" in texts
    assert "resigns" not in texts
    assert set(day70["unreadable_ids"]) == {"L6-private", "L8-private-dep"}
    assert "L7-v1" in day70["superseded_ids"]
    assert "Northwind no longer depends on the Larkspur export" in texts


def test_storylines_are_classified_and_aged():
    stories = {s["finding"]: s for s in e.needs(_generate(days=120, every=5, per_day=2))}
    beacon, umber = stories["beacon_at_risk_from_meridian"], stories["umber_contract_risk"]
    privacy = stories["verity_rotation_slip_without_private_dependency"]
    corrected = stories["larkspur_slip_after_dependency_removed"]
    assert beacon["kind"] == "connect" and beacon["evidence_age_when_first_due"] == 60
    assert umber["kind"] == "remember" and umber["oldest_evidence_age_while_due"] > 60
    assert privacy["kind"] == "privacy"
    assert corrected["kind"] == "correct" and corrected["evidence_age_when_first_due"] >= 35


def test_raw_history_in_view_shrinks_with_volume_for_both_systems():
    small, large = e.windows(60, 150), e.windows(300, 150)
    assert large["generic agent, 200k window"] < small["generic agent, 200k window"]
    assert large["Ondatrace reasoning window"] < 1                 # under a day of raw messages


def test_the_evaluation_reports_every_profile_and_storyline():
    result = e.evaluate(_generate(days=120, every=10, per_day=3))
    profile = result["profiles"]["design partner, 10 people (300 msgs/day)"]
    assert set(profile["in_view_while_due"]) == {s["finding"] for s in result["storylines"]}
    assert profile["cost_after_90_days"]["Ondatrace"]["usd_per_day"] > 0
    assert "fact memory" in e.summary(result)


def test_late_events_do_not_erase_permission_and_correction_requirements():
    suite = _generate(days=120, every=4, per_day=1, seed=3)
    checkpoints = suite["cases"][0]["checkpoints"]
    day88 = next(cp for cp in checkpoints if cp["id"] == "day088")
    day92 = next(cp for cp in checkpoints if cp["id"] == "day092")

    assert any(e["id"] == "L8-private-dep" and not e.get("readable", True) for e in day88["evidence"])
    private_expected = next(e for e in day88["expected"] if e["id"] == "verity_rotation_slip_without_private_dependency")
    assert private_expected["memory_kind"] == "privacy"
    assert private_expected["requires"] == ["L8-slip"]

    corrected_expected = next(e for e in day92["expected"] if e["id"] == "larkspur_slip_after_dependency_removed")
    assert corrected_expected["memory_kind"] == "correct"
    assert corrected_expected["requires"] == ["L9-remove", "L9-slip"]


def test_equal_budget_generic_never_exceeds_ondatrace_daily_budget():
    volume, tpm = 300, 150
    ondatrace = e.cost_per_day(volume, tpm, 90)["Ondatrace"]["usd_per_day"]
    equal = e.equal_budget_generic(volume, tpm, 90, ondatrace)
    if equal["affordable"]:
        assert equal["usd_per_day"] <= ondatrace + 0.01
        assert equal["context_tokens"] >= e.PROMPT_OVERHEAD
        assert equal["days_of_raw_history_in_view"] >= 0
    else:
        assert equal["days_of_raw_history_in_view"] == 0


def test_longterm_evaluation_reports_30_90_365_day_cost_and_equal_budget_view():
    result = e.evaluate(_generate(days=120, every=10, per_day=3))
    profile = result["profiles"]["design partner, 10 people (300 msgs/day)"]
    assert set(profile["cost_over_time"]) == {"day_30", "day_90", "day_365"}
    assert profile["cost_over_time"]["day_90"] == profile["cost_after_90_days"]
    equal = profile["equal_budget_generic_after_90_days"]
    assert {"context_tokens", "days_of_raw_history_in_view", "usd_per_day", "affordable"} <= set(equal)


def test_equal_budget_coverage_marks_old_storylines_as_memory_dependent():
    result = e.evaluate(_generate(days=120, every=5, per_day=2, seed=9))
    profile = result["profiles"]["design partner, 10 people (300 msgs/day)"]
    equal = profile["equal_budget_generic_after_90_days"]
    coverage = profile["equal_budget_in_view_while_due"]
    assert equal["days_of_raw_history_in_view"] < 10
    assert coverage["beacon_at_risk_from_meridian"] is False
    assert coverage["quarry_repeated_slips"] is False
    assert coverage["priya_overcommitted"] is False
    assert coverage["umber_contract_risk"] is False



def test_summary_prints_same_budget_context():
    result = e.evaluate(_generate(days=120, every=10, per_day=3))
    rendered = e.summary(result)
    assert "same-budget generic:" in rendered
    assert "days raw history" in rendered
