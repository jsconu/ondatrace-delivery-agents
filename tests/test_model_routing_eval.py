"""The model-routing evaluation, offline: the cost projection replays the real pipeline with a
stand-in model, and the sorting scorer works -- no paid calls."""

import json
from contextlib import nullcontext

from pmo_agents.llm_client import LLMTurnResult, ToolCall
from scripts import model_routing_eval as e


def test_the_replay_records_what_the_real_pipeline_sends_by_kind(pg_conn, monkeypatch, tmp_path):
    monkeypatch.setattr(pg_conn, "commit", lambda: None)
    from pmo_agents.project_signal_agent import agent as signal_agent
    monkeypatch.setattr(signal_agent, "CLASSIFY_CONCURRENCY", 1)
    suite = {"version": 1, "cases": [{"id": "c", "checkpoints": [
        {"id": "a", "minute": 0, "evidence": [{"id": "x", "text": "Vega launch moves to Oct 20."}], "expected": []},
        {"id": "b", "minute": 1440, "evidence": [{"id": "x", "text": "Vega launch moves to Oct 20."},
                                                  {"id": "y", "text": "Orion API slips a week."}], "expected": []}]}]}
    path = tmp_path / "s.json"
    path.write_text(json.dumps(suite))

    calls = e.replay([str(path)], connect=lambda: nullcontext(pg_conn))

    kinds = [c["kind"] for c in calls]
    assert kinds.count("sorting") == 2                      # one per new message
    assert "reasoning" in kinds and "reading" in kinds
    assert all(c["cacheable_tokens"] == 0 for c in calls if c["kind"] != "reasoning")
    assert any(c["cacheable_tokens"] > 0 for c in calls if c["kind"] == "reasoning")


def test_the_projection_prices_each_routing_option():
    calls = [{"kind": "sorting", "input_tokens": 1000, "cacheable_tokens": 0},
             {"kind": "reasoning", "input_tokens": 10000, "cacheable_tokens": 8000}]
    profile = {**e.DEFAULT_PROFILE, "per_day": {"sorting": 100, "reasoning": 10}, "working_days_per_month": 20}
    out = e.project(calls, profile)
    options = out["options"]
    assert options["luna + sonnet"]["month_by_kind_usd"]["sorting"] < options["haiku + sonnet (current)"]["month_by_kind_usd"]["sorting"]
    assert options["luna + sonnet"]["month_by_kind_usd"]["reasoning"] == options["haiku + sonnet (current)"]["month_by_kind_usd"]["reasoning"]
    # a portfolio-sized reasoning request keeps the measured cacheable share (80%)
    assert out["measured"]["reasoning"]["avg_cacheable_tokens"] == 8000


def test_sorting_is_scored_on_both_the_decision_and_the_name():
    items = [
        {"id": "a", "is_project_work": True, "project": "Halyard", "accept_also": ["Project Halyard"], "difficulty": "hard"},
        {"id": "b", "is_project_work": True, "project": "Kestrel", "accept_also": []},
        {"id": "c", "is_project_work": False, "project": None, "accept_also": []},
        {"id": "d", "is_project_work": False, "project": None, "accept_also": [], "difficulty": "hard"},
    ]
    answers = {"a": {"flagged": True, "name": "project halyard"}, "b": {"flagged": True, "name": "Wren"},
               "c": {"flagged": False, "name": None}, "d": {"flagged": True, "name": "Lunch"}}
    s = e.score_sorting(items, answers)
    assert (s["correct"], s["accuracy"], s["precision"], s["recall"], s["hard_accuracy"]) == (2, 0.5, 0.6667, 1.0, 0.5)
    assert s["wrong"] == ["b", "d"]


def test_the_live_sorting_run_works_end_to_end_on_a_scripted_model(tmp_path):
    dataset = tmp_path / "d.json"
    dataset.write_text(json.dumps({"version": 1, "messages": [
        {"id": "m1", "source": "email", "author": "x", "text": "Halyard cutover moves.", "is_project_work": True,
         "project": "Halyard", "accept_also": []},
        {"id": "m2", "source": "chat", "author": "y", "text": "Lunch?", "is_project_work": False, "project": None, "accept_also": []}]}))

    class Scripted:
        def send(self, system, messages, tools):
            if "Halyard" in messages[0]["content"]:
                call = ToolCall(id="c", name="flag_project_signal", input={"suggested_name": "Halyard", "rationale": "r"})
                return LLMTurnResult(text="", tool_calls=[call], stop_reason="tool_use", raw_content=[], input_tokens=500, output_tokens=40)
            return LLMTurnResult(text="No.", tool_calls=[], stop_reason="end_turn", raw_content=[], input_tokens=400, output_tokens=5)

    out = e.run_sorting("openai:gpt-6-luna", dataset, client=Scripted())
    assert out["accuracy"] == 1.0 and out["usage"]["calls"] == 2 and out["usd_per_correct"] > 0
