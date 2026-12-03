"""Simulated AI: the rule-based stand-in drives the real pipeline end to end, costs nothing, and
every page says it's on."""

import json

import pytest

from pmo_agents import llm_router
from pmo_agents.config import settings
from pmo_agents.llm_simulated import SimulatedClient
from pmo_agents.project_signal_agent import tools as signal_tools


@pytest.fixture()
def simulated(monkeypatch):
    monkeypatch.setattr(settings, "ai_main_model", "simulated:rules")
    monkeypatch.setattr(settings, "ai_light_model", "simulated:rules")
    monkeypatch.setattr(settings, "anthropic_api_key", None)    # proves no provider is needed


def _sort(text):
    prompt = f"Source: email\nAuthor: Dana\nMessage:\n{text}"
    return SimulatedClient().send("s", [{"role": "user", "content": prompt}], signal_tools.TOOL_DEFINITIONS)


def test_sorting_flags_named_work_and_skips_chatter():
    flagged = _sort("Heads up: the Halyard cutover moved to Nov 3.")
    assert flagged.tool_calls[0].input["suggested_name"] == "Halyard"
    assert _sort("Lunch on Friday for Sam's birthday?").tool_calls == []
    assert _sort("Can someone send me the link?").tool_calls == []


def test_routing_both_tiers_to_it_costs_nothing(simulated):
    assert llm_router.simulated()
    client = llm_router.default_client()
    result = client.send("s", [{"role": "user", "content": "hi"}], [])
    assert result.text and (result.input_tokens, result.output_tokens) == (0, 0)
    assert llm_router.billing_equivalent("simulated:rules", 10_000, 1_000) == (0, 0)


def test_the_real_pipeline_runs_on_it_end_to_end(simulated, tmp_path, pg_conn, monkeypatch):
    """The comparison adapter with no stand-in client: every call goes through routing to the rules."""
    import importlib.util
    from contextlib import nullcontext
    from pathlib import Path
    from scripts import comparison_harness as h

    spec = importlib.util.spec_from_file_location("o", Path(__file__).resolve().parents[1] / "benchmarks/comparison/adapters/ondatrace.py")
    o = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(o)
    monkeypatch.setattr(o, "CONNECT", lambda: nullcontext(pg_conn))
    monkeypatch.setattr(pg_conn, "commit", lambda: None)
    from pmo_agents.project_signal_agent import agent as signal_agent
    monkeypatch.setattr(signal_agent, "CLASSIFY_CONCURRENCY", 1)
    suite = {"version": 1, "cases": [{"id": "c", "checkpoints": [
        {"id": "a", "minute": 0, "expected": [], "evidence": [
            {"id": "x", "text": "The Orion API delivery slipped to Oct 20."},
            {"id": "y", "text": "The Vega launch on Oct 15 needs the Orion API."}]}]}]}
    path = tmp_path / "s.json"
    path.write_text(json.dumps(suite))
    s, _ = h.load_suite(path)
    [packet] = list(h.packets(s))
    packet["state_path"] = str(tmp_path / "state.json")

    out = o.respond(packet)

    assert out["cost_usd"] == 0
    insight = next(f for f in out["findings"] if f["id"].startswith("finding:"))
    assert "Orion" in insight["summary"]
    assert set(insight["evidence_ids"]) == {"x", "y"}            # linked to the source naming Orion


def test_the_stand_in_remembers_facts_and_connects_them_later():
    """Its reasoning answer records durable facts from new evidence and links new trouble to them."""
    import json as _json
    sim = SimulatedClient()

    def ask(new, facts=()):
        blocks = [{"text": _json.dumps({"approved_state": {}})},
                  {"text": _json.dumps({"evidence_new_since_last_pass": new, "insights_you_are_tracking": [],
                                        "facts_you_remember": list(facts)})}]
        return sim.send("s", [{"role": "user", "content": blocks}], [{"name": "report_insights"}]).tool_calls[0].input

    first = ask([{"label": "E1", "text": "Beacon's Dec 1 launch depends on the Meridian billing API.", "projects": []}])
    [fact] = first["remember"]
    assert fact["kind"] == "dependency" and fact["evidence"] == ["E1"] and set(fact["projects"]) == {"Beacon", "Meridian"}
    later = ask([{"label": "E9", "text": "Meridian billing API is now expected Dec 10 after the vendor delay.", "projects": []}],
                facts=[{**fact, "sources": ["earlier source, 2026-09-01"]}])
    [insight] = later["insights"]
    assert "Beacon" in insight["headline"] and insight["facts"] == [fact["key"]]


def test_the_stand_in_forgets_an_explicitly_removed_dependency_before_a_later_slip():
    """The long-horizon correction case must exercise fact retirement, not preserve stale impact."""
    import json as _json
    sim = SimulatedClient()

    def ask(new, facts=()):
        blocks = [{"text": _json.dumps({"approved_state": {}})},
                  {"text": _json.dumps({"evidence_new_since_last_pass": new, "insights_you_are_tracking": [],
                                        "facts_you_remember": list(facts)})}]
        return sim.send("s", [{"role": "user", "content": blocks}], [{"name": "report_insights"}]).tool_calls[0].input

    first = ask([{
        "label": "E1",
        "text": "Northwind's Nov 30 launch depends on the Larkspur export, due Nov 15.",
        "projects": ["Northwind", "Larkspur"],
    }])
    [fact] = first["remember"]
    corrected = ask([{
        "label": "E2",
        "text": "Approved architecture change: Northwind no longer depends on the Larkspur export; native export is live.",
        "projects": ["Northwind", "Larkspur"],
    }], facts=[fact])

    assert corrected["remember"] == []
    assert corrected["forget"] == [{
        "key": fact["key"],
        "reason": "Explicit later evidence removes this dependency.",
        "evidence": ["E2"],
    }]

    later = ask([{
        "label": "E3",
        "text": "Larkspur export slipped to Dec 8 after performance testing failed.",
        "projects": ["Larkspur"],
    }], facts=[])

    assert all("Northwind" not in item["headline"] for item in later["insights"])


def test_real_comparison_adapter_retires_corrected_dependency_before_later_slip(
    simulated, tmp_path, pg_conn, monkeypatch,
):
    """Replay the correction storyline through the actual comparison adapter and database."""
    import importlib.util
    from contextlib import nullcontext
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "ondatrace_comparison_correction",
        Path(__file__).resolve().parents[1] / "benchmarks/comparison/adapters/ondatrace.py",
    )
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    monkeypatch.setattr(adapter, "CONNECT", lambda: nullcontext(pg_conn))
    monkeypatch.setattr(pg_conn, "commit", lambda: None)
    from pmo_agents.project_signal_agent import agent as signal_agent
    monkeypatch.setattr(signal_agent, "CLASSIFY_CONCURRENCY", 1)

    state_path = str(tmp_path / "correction-state.json")
    base = {
        "case_id": "corrected_dependency",
        "state_path": state_path,
        "approved_state": {},
        "unreadable_ids": [],
        "superseded_ids": [],
        "withdrawn_ids": [],
    }
    dep = {
        "id": "L9-dep",
        "text": "Northwind's Nov 30 launch depends on the Larkspur export, due Nov 15.",
    }
    correction = {
        "id": "L9-remove",
        "text": "Approved architecture change: Northwind no longer depends on the Larkspur export; native export is live.",
    }
    slip = {
        "id": "L9-slip",
        "text": "Larkspur export slipped to Dec 8 after performance testing failed.",
    }

    adapter.respond({**base, "checkpoint_id": "c/day012", "minute": 12 * 1440, "evidence": [dep]})
    state = json.loads(Path(state_path).read_text())
    org_id = state["org_id"]
    active = pg_conn.execute(
        "SELECT fact_key,status FROM portfolio_facts WHERE org_id=%s AND kind='dependency'",
        (org_id,),
    ).fetchall()
    assert len(active) == 1 and active[0]["status"] == "active"

    adapter.respond({
        **base, "checkpoint_id": "c/day055", "minute": 55 * 1440,
        "evidence": [dep, correction],
    })
    retired = pg_conn.execute(
        "SELECT status,retired_reason FROM portfolio_facts WHERE org_id=%s AND kind='dependency'",
        (org_id,),
    ).fetchall()
    assert len(retired) == 1
    assert retired[0]["status"] == "retired"
    assert retired[0]["retired_reason"].startswith("forgotten:")

    final = adapter.respond({
        **base, "checkpoint_id": "c/day092", "minute": 92 * 1440,
        "evidence": [dep, correction, slip],
    })
    text = " ".join(item["summary"] for item in final["findings"])
    assert "Northwind" not in text
