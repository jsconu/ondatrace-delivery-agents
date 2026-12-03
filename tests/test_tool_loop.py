from pmo_agents.llm_client import LLMTurnResult, ToolCall
from pmo_agents.tool_loop import DEFAULT_CONTINUE, add_user_text, run_tool_loop
from tests.fixtures.personas import FakeLLMClient


def _turn(calls=(), stop="tool_use", text=""):
    tool_calls = [ToolCall(id=cid, name=name, input=inp) for cid, name, inp in calls]
    raw = ([{"type": "text", "text": text}] if text else []) + [
        {"type": "tool_use", "id": c.id, "name": c.name, "input": c.input} for c in tool_calls]
    return LLMTurnResult(text=text, tool_calls=tool_calls, stop_reason=stop, raw_content=raw)


def _run(turns, dispatch, **kw):
    llm = FakeLLMClient(turns)
    messages = [{"role": "user", "content": "Go."}]
    outcome = run_tool_loop(llm, system="s", messages=messages, tools=[], dispatch=dispatch, **kw)
    return outcome, messages, llm


def test_runs_tools_until_the_agent_is_done():
    seen, done = [], {"v": False}
    def dispatch(name, args):
        seen.append(name)
        done["v"] = name == "finish"
        return {"ok": True}
    outcome, messages, _ = _run([_turn([("1", "work", {})]), _turn([("2", "finish", {})])], dispatch, is_done=lambda: done["v"])
    assert seen == ["work", "finish"] and outcome.stopped == "done" and outcome.calls == 2


def test_stops_when_the_model_stops_calling_tools():
    outcome, _, _ = _run([_turn(text="All set.", stop="end_turn")], lambda n, a: {})
    assert outcome.stopped == "no_tool_calls"


def test_a_cut_off_reply_runs_its_complete_calls_and_asks_to_continue():
    seen = []
    def dispatch(name, args):
        seen.append(args)
        return {"error": "incomplete"} if not args else {"ok": True}
    outcome, messages, _ = _run(
        [_turn([("1", "record", {"x": 1}), ("2", "record", {})], stop="max_tokens"), _turn(text="Done.", stop="end_turn")],
        dispatch,
    )
    assert seen == [{"x": 1}, {}]
    last_user = messages[-2]
    assert last_user["role"] == "user" and last_user["content"][-1] == {"type": "text", "text": DEFAULT_CONTINUE}


def test_a_cut_off_reply_with_nothing_usable_asks_again_without_an_empty_turn():
    outcome, messages, llm = _run([_turn(stop="max_tokens"), _turn(text="Done.", stop="end_turn")], lambda n, a: {})
    assert all(m["content"] for m in messages)
    assert DEFAULT_CONTINUE in str(llm.sent_messages_log[1][0]["content"])


def test_a_paused_server_tool_turn_is_sent_back_to_resume():
    outcome, messages, llm = _run(
        [_turn(text="Searching…", stop="pause_turn"), _turn(text="Done.", stop="end_turn")], lambda n, a: {},
    )
    assert len(llm.sent_messages_log) == 2 and messages[1]["role"] == "assistant"


def test_a_failing_tool_is_reported_to_the_model_not_raised():
    def dispatch(name, args):
        raise RuntimeError("database hiccup")
    outcome, messages, _ = _run([_turn([("1", "work", {})]), _turn(text="ok", stop="end_turn")], dispatch)
    assert "tool call failed: database hiccup" in str(messages[2]["content"])


def test_stops_after_max_iterations():
    outcome, _, _ = _run([_turn([("1", "work", {})])] * 3, lambda n, a: {}, max_iterations=3)
    assert outcome.stopped == "max_iterations" and outcome.calls == 3


def test_add_user_text_merges_and_never_repeats():
    messages = [{"role": "user", "content": "Hi"}]
    add_user_text(messages, "Continue.")
    add_user_text(messages, "Continue.")
    assert messages == [{"role": "user", "content": [{"type": "text", "text": "Hi"}, {"type": "text", "text": "Continue."}]}]
    messages.append({"role": "assistant", "content": [{"type": "text", "text": "x"}]})
    add_user_text(messages, "Continue.")
    assert messages[-1] == {"role": "user", "content": "Continue."}
