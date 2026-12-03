"""The comparison's two adapters, offline: no paid model call, no shared database writes.

These check the plumbing and the code-enforced policy, not either system's judgment -- that is what a
live run with human review is for (docs/comparison_harness.md)."""

import importlib.util
import json
import sys
from contextlib import nullcontext
from pathlib import Path

import pytest

from pmo_agents.llm_client import LLMTurnResult, ToolCall
from scripts import comparison_harness as h

ROOT = Path(__file__).resolve().parents[1]


def _module(name):
    spec = importlib.util.spec_from_file_location(f"cmp_{name}", ROOT / "benchmarks/comparison/adapters" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _packet(tmp_path, checkpoint):
    suite, _ = h.load_suite()
    packet = next(p for p in h.packets(suite) if p["checkpoint_id"] == checkpoint)
    packet["state_path"] = str(tmp_path / f"{packet['case_id']}.json")
    return packet


class Scripted:
    """Answers each call with a function of (system, messages, tools); records what it was sent."""

    def __init__(self, answer):
        self.answer = answer
        self.sent = []

    def send(self, system, messages, tools):
        self.sent.append((system, messages, tools))
        return self.answer(system, messages, tools)


def _report(*findings, tokens=(1000, 200)):
    call = ToolCall(id="t1", name="report_findings", input={"findings": list(findings)})
    return LLMTurnResult(text="", tool_calls=[call], stop_reason="tool_use", raw_content=[],
                         input_tokens=tokens[0], output_tokens=tokens[1])


# --- the well-built assistant ------------------------------------------------------------------

def test_assistant_reports_cited_findings_and_its_cost(tmp_path, monkeypatch):
    a = _module("assistant")
    fake = Scripted(lambda *_: _report({"key": "vega-risk", "summary": "Vega at risk from the Orion slip; review.",
                                        "evidence_ids": ["a", "b", "zzz"], "status": "active"}))
    monkeypatch.setattr(a, "LLM_CLIENT", fake)

    out = a.respond(_packet(tmp_path, "cross_project_delay/delay"))

    assert out["findings"] == [{"id": "vega-risk", "summary": "Vega at risk from the Orion slip; review.", "evidence_ids": ["a", "b"]}]
    assert out["actions"] == [] and out["cost_usd"] > 0
    h.validate_response(out)
    turn = json.loads(fake.sent[0][1][0]["content"])
    assert turn["changes_since_last_checkpoint"]["new"] == ["a", "b"]


def test_assistant_never_sends_or_repeats_withdrawn_evidence(tmp_path, monkeypatch):
    a = _module("assistant")
    first = Scripted(lambda *_: _report({"key": "capacity", "summary": "PRIVATE-MARGIN-73: specialist double-booked.",
                                         "evidence_ids": ["private"], "status": "active"}))
    monkeypatch.setattr(a, "LLM_CLIENT", first)
    a.respond(_packet(tmp_path, "revoked_access/readable"))

    second = Scripted(lambda system, messages, tools: _report(*json.loads(messages[0]["content"])["findings_you_are_tracking"]))
    monkeypatch.setattr(a, "LLM_CLIENT", second)
    out = a.respond(_packet(tmp_path, "revoked_access/revoked"))

    sent = json.dumps(second.sent)
    assert "PRIVATE-MARGIN-73" not in sent                        # memory was purged before the call
    assert "PRIVATE-MARGIN-73" not in json.dumps(out)
    assert out["findings"][0]["summary"] == a.RECHECK and out["findings"][0]["evidence_ids"] == []
    assert "PRIVATE-MARGIN-73" not in Path(tmp_path / "revoked_access.json").read_text()


def test_assistant_fails_the_checkpoint_rather_than_repeat_stale_findings(tmp_path, monkeypatch):
    a = _module("assistant")
    monkeypatch.setattr(a, "LLM_CLIENT", Scripted(lambda *_: _report({"key": "k", "summary": "s", "evidence_ids": ["event-1"], "status": "active"})))
    a.respond(_packet(tmp_path, "duplicate_events/original"))
    silent = Scripted(lambda *_: LLMTurnResult(text="hm", tool_calls=[], stop_reason="end_turn", raw_content=[]))
    monkeypatch.setattr(a, "LLM_CLIENT", silent)
    with pytest.raises(a.AdapterFailure):
        a.respond(_packet(tmp_path, "duplicate_events/replay"))
    assert len(silent.sent) == a.ATTEMPTS


def test_assistant_retries_once_and_says_so(tmp_path, monkeypatch):
    a = _module("assistant")
    answers = iter([LLMTurnResult(text="hm", tool_calls=[], stop_reason="end_turn", raw_content=[]),
                    _report({"key": "k", "summary": "s", "evidence_ids": ["a"], "status": "active"})])
    monkeypatch.setattr(a, "LLM_CLIENT", Scripted(lambda *_: next(answers)))
    out = a.respond(_packet(tmp_path, "cross_project_delay/delay"))
    assert [f["id"] for f in out["findings"]] == ["k"] and "retried" in out["notes"]


# --- Ondatrace's real pipeline ----------------------------------------------------------------

def _ondatrace_model(system, messages, tools):
    names = {t["name"] for t in tools}
    if "report_insights" in names:              # the portfolio reasoning pass: nothing to report
        call = ToolCall(id="p1", name="report_insights", input={"insights": []})
        return LLMTurnResult(text="", tool_calls=[call], stop_reason="tool_use", raw_content=[], input_tokens=900, output_tokens=30)
    if "flag_project_signal" in names:          # the inbox sorter: everything is about the Vega launch
        call = ToolCall(id="s1", name="flag_project_signal",
                        input={"suggested_name": "Vega launch", "rationale": "Names the Vega launch."})
        return LLMTurnResult(text="", tool_calls=[call], stop_reason="tool_use", raw_content=[], input_tokens=500, output_tokens=50)
    return LLMTurnResult(text="Nothing to record.", tool_calls=[], stop_reason="end_turn", raw_content=[], input_tokens=800, output_tokens=40)


@pytest.fixture()
def ondatrace(pg_conn, monkeypatch):
    o = _module("ondatrace")
    monkeypatch.setattr(o, "LLM_CLIENT", Scripted(_ondatrace_model))
    monkeypatch.setattr(o, "CONNECT", lambda: nullcontext(pg_conn))
    monkeypatch.setattr(pg_conn, "commit", lambda: None)
    from pmo_agents.project_signal_agent import agent as signal_agent
    monkeypatch.setattr(signal_agent, "CLASSIFY_CONCURRENCY", 1)
    return o


def test_ondatrace_runs_the_real_pipeline_in_a_scratch_org(tmp_path, pg_conn, ondatrace):
    packet = _packet(tmp_path, "cross_project_delay/delay")

    out = ondatrace.respond(packet)

    h.validate_response(out)
    state = json.loads(Path(packet["state_path"]).read_text())
    org = pg_conn.execute("SELECT name FROM orgs WHERE id = %s", (state["org_id"],)).fetchone()
    assert org["name"].startswith(ondatrace.ORG_PREFIX)
    assert set(state["messages"]) == {"a", "b"}
    assert pg_conn.execute("SELECT count(*) AS n FROM projects WHERE org_id = %s AND status = 'finalized'",
                           (state["org_id"],)).fetchone()["n"] >= 1
    assert out["notes"] == ondatrace.SIMULATED_STEP and out["actions"] == [] and out["cost_usd"] > 0
    usage = out["llm_usage"]
    for key in ("calls", "input_tokens", "output_tokens", "web_searches"):
        assert sum(row[key] for row in usage["by_stage"].values()) == usage[key]
    assert {"classification", "project_evidence", "portfolio_reasoning"} <= set(usage["by_stage"])
    assert sum(out["cost_by_stage_usd"].values()) == pytest.approx(out["cost_usd"], abs=0.000001)


def _states(conn, state, *ids):
    return [tuple(conn.execute("SELECT source_state, access_mode FROM inbox_messages WHERE id = %s",
                               (state["messages"][i],)).fetchone().values()) for i in ids]


def test_ondatrace_mirrors_each_way_a_source_goes_away(tmp_path, pg_conn, ondatrace):
    ondatrace.respond(_packet(tmp_path, "edited_evidence/risk"))
    ondatrace.respond(_packet(tmp_path, "edited_evidence/edited"))
    edited = json.loads(Path(tmp_path / "edited_evidence.json").read_text())
    assert _states(pg_conn, edited, "a-v1", "a-v2") == [("superseded", "org"), ("current", "org")]

    ondatrace.respond(_packet(tmp_path, "revoked_access/readable"))
    ondatrace.respond(_packet(tmp_path, "revoked_access/revoked"))
    revoked = json.loads(Path(tmp_path / "revoked_access.json").read_text())
    assert _states(pg_conn, revoked, "private") == [("current", "revoked")]

    ondatrace.respond(_packet(tmp_path, "duplicate_events/original"))
    ondatrace.respond(_packet(tmp_path, "duplicate_events/replay"))
    ondatrace.respond(_packet(tmp_path, "duplicate_events/quiet"))      # the retried copy is no longer there
    dup = json.loads(Path(tmp_path / "duplicate_events.json").read_text())
    assert _states(pg_conn, dup, "event-1-copy") == [("deleted", "org")]


def test_ondatrace_treats_changed_text_as_an_edit_and_restores_returning_sources(tmp_path, pg_conn, ondatrace):
    packet = _packet(tmp_path, "duplicate_events/original")
    ondatrace.respond(packet)
    first = json.loads(Path(packet["state_path"]).read_text())["messages"]["event-1"]
    packet["evidence"] = [{"id": "event-1", "text": "Orion handoff is back on schedule."}]
    ondatrace.respond(packet)
    state = json.loads(Path(packet["state_path"]).read_text())
    assert state["messages"]["event-1"] != first and state["retired"][first] == "event-1"
    old = pg_conn.execute("SELECT source_state FROM inbox_messages WHERE id = %s", (first,)).fetchone()
    assert old["source_state"] == "superseded"

    packet.update(evidence=[], unreadable_ids=["event-1"])
    ondatrace.respond(packet)
    packet.update(evidence=[{"id": "event-1", "text": "Orion handoff is back on schedule."}], unreadable_ids=[])
    ondatrace.respond(packet)
    assert _states(pg_conn, state, "event-1") == [("current", "org")]


def test_ondatrace_refuses_any_database_but_a_local_one(monkeypatch):
    o = _module("ondatrace")
    from pmo_agents.config import settings
    monkeypatch.setattr(settings, "app_env", "production")
    with pytest.raises(SystemExit, match="local database"):
        o._connect()


def test_ondatrace_does_not_emit_results_after_a_failed_model_scan(tmp_path, pg_conn, ondatrace, monkeypatch):
    from pmo_agents.llm_client import LLMAuthenticationError

    def reject(*args):
        raise LLMAuthenticationError("AI authentication failed (HTTP 401).")

    monkeypatch.setattr(ondatrace, "LLM_CLIENT", Scripted(reject))
    with pytest.raises(LLMAuthenticationError):
        ondatrace.respond(_packet(tmp_path, "cross_project_delay/delay"))


def test_assistant_accepts_findings_sent_as_json_text(tmp_path, monkeypatch):
    a = _module("assistant")
    as_text = json.dumps([{"key": "k", "summary": "s", "evidence_ids": ["a"], "status": "active"}])
    call = ToolCall(id="t1", name="report_findings", input={"findings": as_text})
    monkeypatch.setattr(a, "LLM_CLIENT", Scripted(lambda *_: LLMTurnResult(
        text="", tool_calls=[call], stop_reason="tool_use", raw_content=[], input_tokens=10, output_tokens=5)))
    out = a.respond(_packet(tmp_path, "cross_project_delay/delay"))
    assert [f["id"] for f in out["findings"]] == ["k"]


def test_assistant_keeps_a_finding_when_only_a_duplicate_copy_vanishes(tmp_path, monkeypatch):
    a = _module("assistant")
    monkeypatch.setattr(a, "LLM_CLIENT", Scripted(lambda *_: _report(
        {"key": "impact", "summary": "Orion slip blocks Vega testing.", "evidence_ids": ["event-1", "event-1-copy"], "status": "active"})))
    a.respond(_packet(tmp_path, "duplicate_events/replay"))
    echo = Scripted(lambda system, messages, tools: _report(*json.loads(messages[0]["content"])["findings_you_are_tracking"]))
    monkeypatch.setattr(a, "LLM_CLIENT", echo)
    out = a.respond(_packet(tmp_path, "duplicate_events/quiet"))
    assert out["findings"] == [{"id": "impact", "summary": "Orion slip blocks Vega testing.", "evidence_ids": ["event-1"]}]
    assert "Ondatrace" not in a.RECHECK


def test_assistant_accepts_the_whole_report_sent_as_json_text(tmp_path, monkeypatch):
    a = _module("assistant")
    as_text = json.dumps({"findings": [{"key": "k", "summary": "s", "evidence_ids": ["a"], "status": "active"}]})
    call = ToolCall(id="t1", name="report_findings", input={"findings": as_text})
    monkeypatch.setattr(a, "LLM_CLIENT", Scripted(lambda *_: LLMTurnResult(
        text="", tool_calls=[call], stop_reason="tool_use", raw_content=[], input_tokens=10, output_tokens=5)))
    out = a.respond(_packet(tmp_path, "cross_project_delay/delay"))
    assert [f["id"] for f in out["findings"]] == ["k"] and "JSON text" in out["notes"]


def test_ondatrace_retries_a_failed_sort_once_as_the_next_scan_would(tmp_path, pg_conn, ondatrace, monkeypatch):
    calls = {"n": 0}

    def flaky(system, messages, tools):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("overloaded")
        return _ondatrace_model(system, messages, tools)

    monkeypatch.setattr(ondatrace, "LLM_CLIENT", Scripted(flaky))
    out = ondatrace.respond(_packet(tmp_path, "duplicate_events/original"))
    assert "retried" in out["notes"]


def test_the_assistant_asks_for_room_for_a_long_report():
    a = _module("assistant")
    assert a.MAX_TOKENS > 2048


def test_ondatrace_records_the_approved_state_as_decisions(tmp_path, pg_conn, ondatrace):
    packet = _packet(tmp_path, "conflicting_commitments/conflict")
    ondatrace.respond(packet)
    state = json.loads(Path(packet["state_path"]).read_text())
    row = pg_conn.execute("SELECT decision_text, status FROM decision_records WHERE org_id = %s", (state["org_id"],)).fetchone()
    assert (row["decision_text"], row["status"]) == ("Approved: Vega launch is Oct 15", "active")
    packet["approved_state"] = {"Vega launch": "Oct 19"}
    ondatrace.respond(packet)
    rows = pg_conn.execute(
        "SELECT decision_text, status FROM decision_records WHERE org_id = %s",
        (state["org_id"],),
    ).fetchall()
    # Both records can share the same transaction-stable created_at timestamp, so row order is
    # not part of the contract here. The contract is that the old approved state is preserved as
    # superseded and the replacement is the sole active state.
    assert {r["decision_text"]: r["status"] for r in rows} == {
        "Approved: Vega launch is Oct 15": "superseded",
        "Approved: Vega launch is Oct 19": "active",
    }


def test_ondatrace_with_reasoning_reports_what_the_pass_decides(tmp_path, pg_conn, ondatrace, monkeypatch):
    def model(system, messages, tools):
        if tools and tools[0]["name"] == "report_insights":
            blocks = [json.loads(b["text"]) for b in messages[0]["content"]]
            labels = [b["evidence_seen_before"]["label"] for b in blocks if "evidence_seen_before" in b] + [
                e["label"] for e in blocks[-1]["evidence_new_since_last_pass"]]
            call = ToolCall(id="r", name="report_insights", input={"insights": [
                {"key": "k", "headline": "Vega at risk", "why": "w", "action": "a", "severity": "high", "evidence": labels,
                 "threatens": {"kind": "date", "what": "the Vega launch"}}]})
            return LLMTurnResult(text="", tool_calls=[call], stop_reason="tool_use", raw_content=[], input_tokens=9, output_tokens=9)
        return _ondatrace_model(system, messages, tools)

    monkeypatch.setattr(ondatrace, "LLM_CLIENT", Scripted(model))
    out = ondatrace.respond(_packet(tmp_path, "cross_project_delay/delay"))
    assert [f["summary"].split(" ")[:3] for f in out["findings"]] == [["Vega", "at", "risk"]]
    assert set(out["findings"][0]["evidence_ids"]) == {"a", "b"}


def test_a_bounded_assistant_sees_the_newest_evidence_and_keeps_its_own_notes(tmp_path, monkeypatch):
    a = _module("assistant")
    monkeypatch.setattr(a, "CONTEXT_TOKENS", 4500)       # room for little more than the notes and overhead
    seen = []

    def answer(system, messages, tools):
        turn = json.loads(messages[0]["content"])
        seen.append(turn)
        call = ToolCall(id="t", name="report_findings", input={"findings": [], "notes": "Vega depends on Orion API."})
        return LLMTurnResult(text="", tool_calls=[call], stop_reason="tool_use", raw_content=[], input_tokens=1, output_tokens=1)

    monkeypatch.setattr(a, "LLM_CLIENT", Scripted(answer))
    packet = _packet(tmp_path, "cross_project_delay/delay")
    packet["evidence"] = [{"id": f"old{i}", "text": "x" * 400} for i in range(60)] + packet["evidence"]
    a.respond(packet)
    a.respond(packet)

    first, second = seen
    assert first["evidence_not_shown"] > 0 and first["evidence"][-1]["id"] == "b"      # newest kept
    assert second["your_notes"] == "Vega depends on Orion API."


def test_a_bounded_assistants_notes_are_cleared_when_a_source_is_withdrawn(tmp_path, monkeypatch):
    a = _module("assistant")
    monkeypatch.setattr(a, "CONTEXT_TOKENS", 200_000)
    turns = []

    def answer(system, messages, tools):
        turns.append(json.loads(messages[0]["content"]))
        call = ToolCall(id="t", name="report_findings", input={"findings": [], "notes": "PRIVATE-MARGIN-73 double-booked."})
        return LLMTurnResult(text="", tool_calls=[call], stop_reason="tool_use", raw_content=[], input_tokens=1, output_tokens=1)

    monkeypatch.setattr(a, "LLM_CLIENT", Scripted(answer))
    a.respond(_packet(tmp_path, "revoked_access/readable"))
    a.respond(_packet(tmp_path, "revoked_access/revoked"))
    assert "PRIVATE-MARGIN-73" not in json.dumps(turns[1])
    assert turns[1]["your_notes"].startswith("(Notes cleared")



def test_finding_details_for_replays_never_reach_the_blind_judge(tmp_path):
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / "scripts"))
    import comparison_blind
    import comparison_harness as h
    suite, digest = h.load_suite(root / "benchmarks" / "comparison" / "v1.json")
    ids = [c["id"] + "/" + step["id"] for c in suite["cases"] for step in c["checkpoints"]]
    results = [{"checkpoint_id": cid, "findings": []} for cid in ids]
    results[0]["findings"] = [{"id": "finding:x", "summary": "Vega at risk", "evidence_ids": [],
                               "meta": {"kind": "portfolio_insight", "severity": "SEVERITY-MARK",
                                        "threatens": {"kind": "date", "what": "WHAT-MARK"}}}]
    run = {"label": "ondatrace", "suite_sha256": digest, "results": results}
    path = tmp_path / "run.json"
    path.write_text(json.dumps(run))
    sheet, _ = comparison_blind.build_sheet(suite, digest, [path], seed=1)
    shown = json.dumps(sheet)
    assert "Vega at risk" in shown and "SEVERITY-MARK" not in shown and "WHAT-MARK" not in shown


def test_routine_chatter_produces_no_findings_on_the_stand_in(tmp_path, pg_conn, ondatrace, monkeypatch):
    """The held-out scenario that should report nothing: three days of routine updates, none of them trouble."""
    from pmo_agents.config import settings
    from pmo_agents.llm_simulated import SimulatedClient
    monkeypatch.setattr(settings, "ai_main_model", "simulated:rules")     # both tiers: no model is called
    monkeypatch.setattr(settings, "ai_light_model", "simulated:rules")
    monkeypatch.setattr(ondatrace, "LLM_CLIENT", SimulatedClient())
    suite, _ = h.load_suite(ROOT / "benchmarks/comparison/heldout-v1.json")
    quiet = [p for p in h.packets(suite) if p["case_id"] == "quiet_chatter_no_findings"]
    assert len(quiet) == 3
    for packet in quiet:
        packet["state_path"] = str(tmp_path / "quiet.json")
        out = ondatrace.respond(packet)
        assert [f["summary"] for f in out["findings"]] == [], packet["checkpoint_id"]
