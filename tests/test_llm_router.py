"""Model routing and the OpenAI client, offline: no network, no paid calls."""

from types import SimpleNamespace

import pytest

from pmo_agents import llm_router as r
from pmo_agents.config import settings
from pmo_agents.llm_client import (
    CountingLLMClient, LLMAuthenticationError, LLMConfigurationError, for_model, for_stage,
)
from pmo_agents.tool_loop import run_tool_loop

TOOL = {"name": "report", "description": "Report.", "input_schema": {"type": "object", "properties": {"n": {"type": "integer"}}}}


class Post:
    """Stands in for httpx.post: answers from a script and records every request."""

    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []

    def __call__(self, url, json, timeout, headers):
        self.requests.append(json)
        status, body = self.answers.pop(0)
        return SimpleNamespace(status_code=status, json=lambda: body)


def _response(text=None, calls=(), status="completed", reason=None, inp=1000, out=100, cached=0, reasoning=True):
    """A Responses API body: optional reasoning item, function calls, then the message."""
    output = [{"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "ENC"}] if reasoning else []
    output += [{"type": "function_call", "id": f"fc_{cid}", "call_id": cid, "name": name, "arguments": args}
               for cid, name, args in calls]
    if text is not None:
        output.append({"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]})
    body = {"status": status, "output": output,
            "usage": {"input_tokens": inp, "output_tokens": out, "input_tokens_details": {"cached_tokens": cached}}}
    if reason:
        body["incomplete_details"] = {"reason": reason}
    return body


def test_tiers_default_to_the_anthropic_models_and_can_be_routed(monkeypatch):
    assert r.main_model() == f"anthropic:{settings.anthropic_model}"
    assert r.light_model() == f"anthropic:{settings.anthropic_light_model}"
    monkeypatch.setattr(settings, "ai_light_model", "openai:gpt-6-luna")
    assert r.light_model() == "openai:gpt-6-luna" and r.spec("claude-x") == "anthropic:claude-x"


def test_each_call_is_recorded_at_its_models_price():
    # Luna at $0.10/$0.50 against the standard $2/$10: 1/20 of the tokens, cached input at 0.1x.
    assert r.billing_equivalent("openai:gpt-6-luna", 10_000, 1_000) == (500, 50)
    assert r.billing_equivalent("openai:gpt-6-luna", 0, 0, cache_read=10_000) == (50, 0)
    assert r.billing_equivalent("openai:unknown-model", 1000, 100) == (1000, 100)   # never priced at zero


def test_the_routed_client_sends_each_tier_to_its_provider(monkeypatch):
    made = []

    class Fake:
        def __init__(self, model):
            self.model = model

        def send(self, system, messages, tools):
            made.append(self.model)
            return SimpleNamespace(input_tokens=1, output_tokens=1, web_searches=0, cache_read_tokens=0, cache_write_tokens=0)

    monkeypatch.setattr(r, "client_for", lambda model, max_tokens=2048, cache=False: Fake(model))
    monkeypatch.setattr(settings, "ai_light_model", "openai:gpt-6-luna")
    meter = CountingLLMClient(r.default_client())
    meter.send("s", [], [])
    for_model(meter, r.light_model()).send("s", [], [])
    assert made == [r.main_model(), "openai:gpt-6-luna"] and meter.usage["calls"] == 2


def test_messages_and_tools_translate_to_openai():
    messages = [
        {"role": "user", "content": [{"type": "text", "text": "part 1", "cache_control": {"type": "ephemeral"}},
                                     {"type": "text", "text": " part 2"}]},
        {"role": "assistant", "content": [{"type": "thinking", "thinking": "", "signature": "anthropic-only"},
                                          {"type": "text", "text": "Checking."},
                                          {"type": "tool_use", "id": "c1", "name": "report", "input": {"n": 3}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c1", "content": '{"ok": true}'}]},
    ]
    out = r.to_openai_input(messages)
    assert out[0] == {"role": "user", "content": "part 1 part 2"}
    assert out[1] == {"role": "assistant", "content": "Checking."}   # Anthropic's thinking block is dropped
    assert out[2] == {"type": "function_call", "call_id": "c1", "name": "report", "arguments": '{"n": 3}'}
    assert out[3] == {"type": "function_call_output", "call_id": "c1", "output": '{"ok": true}'}
    tool = r.to_openai_tools([TOOL])[0]
    assert tool == {"type": "function", "name": "report", "description": "Report.",
                    "parameters": TOOL["input_schema"], "strict": False}
    with pytest.raises(LLMConfigurationError, match="server tool"):
        r.to_openai_tools([{"type": "web_search_20250305", "name": "web_search"}])


def test_a_whole_tool_conversation_runs_on_openai(monkeypatch):
    monkeypatch.setattr(settings, "openai_reasoning_effort", "low")
    post = Post((200, _response(calls=[("c1", "report", '{"n": 2}')], inp=1200, cached=1000)),
                (200, _response(text="Done.", inp=1300, out=10)))
    client = r.OpenAIClient("gpt-6-luna", post=post)
    seen = []
    run_tool_loop(client, system="sys", messages=[{"role": "user", "content": "go"}], tools=[TOOL],
                  dispatch=lambda name, args: seen.append((name, args)) or {"ok": True}, max_iterations=4)
    assert seen == [("report", {"n": 2})]
    first, second = post.requests
    assert first["store"] is False and first["instructions"] == "sys" and first["reasoning"] == {"effort": "low"}
    assert first["max_output_tokens"] == 2048
    # The reasoning item and the call it led to go back verbatim, followed by the tool's output.
    assert [i.get("type") for i in second["input"]] == [None, "reasoning", "function_call", "function_call_output"]
    assert second["input"][1]["encrypted_content"] == "ENC" and second["input"][2]["id"] == "fc_c1"
    assert second["input"][3] == {"type": "function_call_output", "call_id": "c1", "output": '{"ok": true}'}


def test_usage_and_stop_reasons_come_back_in_the_common_shape():
    result = r.from_openai_response("gpt-6-luna", _response(calls=[("c1", "report", "not json")],
                                                            inp=2000, out=200, cached=1000))
    assert result.stop_reason == "tool_use" and result.tool_calls[0].input == {"_unparsed": "not json"}
    assert result.cache_read_tokens == 1000 and result.model == "openai:gpt-6-luna"
    assert (result.input_tokens, result.output_tokens) == r.billing_equivalent("openai:gpt-6-luna", 1000, 200, cache_read=1000)
    cut_off = _response(status="incomplete", reason="max_output_tokens")
    assert r.from_openai_response("m", cut_off).stop_reason == "max_tokens"
    assert r.from_openai_response("m", _response(text="x")).stop_reason == "end_turn"
    refusal = {"output": [{"type": "message", "content": [{"type": "refusal", "refusal": "No."}]}]}
    assert r.from_openai_response("m", refusal).stop_reason == "refusal"


def test_stage_models_route_one_stage_and_never_switch_simulated_runs_to_paid(monkeypatch):
    made = []

    class Fake:
        def __init__(self, model):
            self.model = model

        def send(self, system, messages, tools):
            made.append(self.model)
            return SimpleNamespace(input_tokens=10, output_tokens=1, web_searches=0, cache_read_tokens=0,
                                   cache_write_tokens=0, model=self.model)

    monkeypatch.setattr(r, "client_for", lambda model, max_tokens=2048, cache=False: Fake(model))
    monkeypatch.setattr(settings, "ai_main_model", "anthropic:claude-sonnet-5")
    monkeypatch.setattr(settings, "ai_light_model", "anthropic:claude-haiku-4-5-20251001")
    monkeypatch.setattr(settings, "ai_stage_models", {"classification": "openai:gpt-6-luna",
                                                      "portfolio_reasoning": "anthropic:claude-opus-5-5"})
    meter = CountingLLMClient(r.default_client())
    for_stage(for_model(meter, r.light_model()), "classification").send("s", [], [])
    for_stage(meter, "portfolio_reasoning").send("s", [], [])
    meter.with_stage("project_cycle").send("s", [], [])                 # no override: its tier
    for_stage(r.default_client(), "portfolio_reasoning").send("s", [], [])   # unmetered clients too
    assert made == ["openai:gpt-6-luna", "anthropic:claude-opus-5-5", "anthropic:claude-sonnet-5",
                    "anthropic:claude-opus-5-5"]
    assert meter.usage["by_model"]["anthropic:claude-opus-5-5"] == {"calls": 1, "input_tokens": 10, "output_tokens": 1}
    assert set(meter.usage["by_stage"]) == {"classification", "portfolio_reasoning", "project_cycle"}

    monkeypatch.setattr(settings, "ai_light_model", "simulated:rules")
    assert r.stage_model("portfolio_reasoning") is None and r.stage_models() == {}


def test_opus_is_priced():
    # $4/$20 against the standard $2/$10, cache reads at 0.05x.
    assert r.billing_equivalent("anthropic:claude-opus-5-5", 1000, 100, cache_read=1000) == (2100, 200)


def test_openai_failures_are_safe_and_clear(monkeypatch):
    with pytest.raises(LLMAuthenticationError, match="OPENAI_API_KEY"):
        r.OpenAIClient("m", post=Post((401, {}))).send("s", [{"role": "user", "content": "x"}], [])
    with pytest.raises(RuntimeError) as failed:
        r.OpenAIClient("m", post=Post((500, {"error": {"message": "PRIVATE-73 echoed"}}))).send("s", [], [])
    assert "PRIVATE-73" not in str(failed.value)
    monkeypatch.setattr(settings, "openai_api_key", None)
    with pytest.raises(LLMConfigurationError, match="OPENAI_API_KEY"):
        r.OpenAIClient("m").send("s", [], [])


def test_anthropic_drops_openai_items_from_a_stored_conversation_and_names_its_model(monkeypatch):
    from pmo_agents.llm_client import ClaudeClient
    sent = []
    reply = SimpleNamespace(content=[SimpleNamespace(type="text", text="ok")], stop_reason="end_turn",
                            usage=SimpleNamespace(input_tokens=10, output_tokens=2))
    client = ClaudeClient(model="claude-opus-5-5")
    client._client = SimpleNamespace(messages=SimpleNamespace(create=lambda **request: sent.append(request) or reply))
    history = [{"role": "user", "content": "hi"},
               {"role": "assistant", "content": [{"type": r.OPENAI_ITEM, "item": {"type": "reasoning"}},
                                                 {"type": "text", "text": "Hello."}]},
               {"role": "user", "content": "again"}]
    result = client.send("sys", history, [])
    assert sent[0]["messages"][1]["content"] == [{"type": "text", "text": "Hello."}]
    assert result.model == "anthropic:claude-opus-5-5"


def test_every_kind_of_client_routes_a_stage_the_same_way(monkeypatch):
    """Stage routing lives in one place (llm_client.to_stage_model), whether or not the client meters."""
    from pmo_agents.llm_usage import RecordingLLMClient
    made = []

    class Fake:
        def __init__(self, model):
            self.model = model

        def send(self, system, messages, tools):
            made.append(self.model)
            return SimpleNamespace(input_tokens=1, output_tokens=1, web_searches=0, cache_read_tokens=0,
                                   cache_write_tokens=0, model=self.model)

    monkeypatch.setattr(r, "client_for", lambda model, max_tokens=2048, cache=False: Fake(model))
    monkeypatch.setattr(settings, "ai_main_model", "anthropic:claude-sonnet-5")
    monkeypatch.setattr(settings, "ai_stage_models", {"portfolio_reasoning": "anthropic:claude-opus-5-5"})
    recording = RecordingLLMClient(r.default_client(), "org")
    monkeypatch.setattr("pmo_agents.llm_usage.record_on_demand", lambda *a, **k: None)
    for client in (CountingLLMClient(r.default_client()), r.default_client(), recording):
        for_stage(client, "portfolio_reasoning").send("s", [], [])
    assert made == ["anthropic:claude-opus-5-5"] * 3


def test_blank_anthropic_model_settings_fall_back_to_the_defaults(monkeypatch):
    from pmo_agents.config import Settings
    monkeypatch.setenv("ANTHROPIC_MODEL", "")
    monkeypatch.setenv("ANTHROPIC_LIGHT_MODEL", "  ")
    s = Settings(_env_file=None)
    assert s.anthropic_model == Settings.model_fields["anthropic_model"].default
    assert s.anthropic_light_model == Settings.model_fields["anthropic_light_model"].default
