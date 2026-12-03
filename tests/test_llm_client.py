from types import SimpleNamespace

import pytest

from pmo_agents.llm_client import (
    ClaudeClient, CountingLLMClient, LLMAuthenticationError, LLMConfigurationError, LLMTurnResult,
)


def _result(input_tokens=0, output_tokens=0):
    return LLMTurnResult(
        text="hi", tool_calls=[], stop_reason="end_turn", raw_content=[],
        input_tokens=input_tokens, output_tokens=output_tokens,
    )


class _Scripted:
    def __init__(self, results):
        self._results = list(results)

    def send(self, system, messages, tools):
        outcome = self._results.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def test_a_result_that_reports_no_usage_counts_as_zero_tokens():
    assert _result().input_tokens == 0 and _result().output_tokens == 0


def test_the_counting_client_totals_calls_and_tokens():
    client = CountingLLMClient(_Scripted([_result(100, 20), _result(50, 5)]))

    client.send("s", [], [])
    client.send("s", [], [])

    assert client.usage == {"calls": 2, "input_tokens": 150, "output_tokens": 25, "web_searches": 0}


def test_a_failed_call_still_counts_as_a_call():
    """A cap should err toward stopping early: a call that raised may still have cost something."""
    client = CountingLLMClient(_Scripted([RuntimeError("api down"), _result(10, 1)]))

    try:
        client.send("s", [], [])
    except RuntimeError:
        pass
    client.send("s", [], [])

    assert client.usage == {"calls": 2, "input_tokens": 10, "output_tokens": 1, "web_searches": 0}


def test_the_claude_client_reports_the_usage_the_api_returned():
    """ClaudeClient normally builds a real Anthropic client; only its response handling is under
    test here, so it is built without one and given a stub."""
    response = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="hello")], stop_reason="end_turn",
        usage=SimpleNamespace(input_tokens=123, output_tokens=45),
    )
    client = ClaudeClient.__new__(ClaudeClient)
    client._client = SimpleNamespace(messages=SimpleNamespace(create=lambda **kwargs: response))

    result = client.send("system", [{"role": "user", "content": "x"}], [])

    assert (result.text, result.input_tokens, result.output_tokens) == ("hello", 123, 45)


def test_the_counting_client_totals_web_searches():
    searched = LLMTurnResult(text="", tool_calls=[], stop_reason="end_turn", raw_content=[], web_searches=3)
    client = CountingLLMClient(_Scripted([searched, searched]))

    client.send("s", [], [])
    client.send("s", [], [])

    assert client.usage["web_searches"] == 6


def test_the_claude_client_reports_web_searches_billed_per_search():
    response = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="hi")], stop_reason="end_turn",
        usage=SimpleNamespace(input_tokens=1, output_tokens=1, server_tool_use=SimpleNamespace(web_search_requests=4)),
    )
    client = ClaudeClient.__new__(ClaudeClient)
    client._client = SimpleNamespace(messages=SimpleNamespace(create=lambda **kwargs: response))

    assert client.send("system", [{"role": "user", "content": "x"}], []).web_searches == 4


def test_an_empty_environment_variable_means_the_default():
    """Railway leaves a cleared variable set to "", which would otherwise send an empty model name."""
    import os
    from unittest import mock

    from pmo_agents.config import Settings

    with mock.patch.dict(os.environ, {"ANTHROPIC_MODEL": "", "LOG_LEVEL": ""}):
        settings = Settings()
    assert settings.anthropic_model == Settings.model_fields["anthropic_model"].default
    assert settings.log_level == "INFO"


def test_missing_credentials_fail_before_the_sdk_is_constructed(monkeypatch):
    import anthropic
    from pmo_agents.config import settings

    monkeypatch.setattr(settings, "anthropic_api_key", None)
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kwargs: pytest.fail("SDK should not be constructed"))
    client = ClaudeClient()
    with pytest.raises(LLMConfigurationError, match="Configure ANTHROPIC_API_KEY"):
        client.send("system", [], [])


def test_concurrent_first_calls_share_one_sdk_client(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import anthropic
    from pmo_agents.config import settings

    monkeypatch.setattr(settings, "anthropic_api_key", "diagnostic-test-key")
    constructed = []
    response = SimpleNamespace(content=[], stop_reason="end_turn", usage=None)

    def create(**kwargs):
        constructed.append(kwargs)
        return SimpleNamespace(messages=SimpleNamespace(create=lambda **kwargs: response))

    monkeypatch.setattr(anthropic, "Anthropic", create)
    client = ClaudeClient()
    assert constructed == []
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert len(list(pool.map(lambda _: client.send("system", [], []), range(8)))) == 8
    assert len(constructed) == 1


def test_key_whitespace_is_trimmed_without_changing_the_key(monkeypatch):
    from pmo_agents.config import Settings

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert Settings(_env_file=None, anthropic_api_key="  diagnostic-test-key\n").anthropic_api_key == "diagnostic-test-key"
    assert Settings(_env_file=None, anthropic_api_key=" \n").anthropic_api_key is None


def test_authentication_failure_does_not_expose_provider_details():
    import anthropic
    response = SimpleNamespace(status_code=401, headers={}, request=SimpleNamespace())

    def reject(**kwargs):
        raise anthropic.AuthenticationError("sensitive-provider-details", response=response, body=None)

    client = ClaudeClient.__new__(ClaudeClient)
    client._client = SimpleNamespace(messages=SimpleNamespace(create=reject))
    with pytest.raises(LLMAuthenticationError, match="HTTP 401") as caught:
        client.send("system", [], [])
    assert "sensitive-provider-details" not in str(caught.value)
    assert caught.value.__suppress_context__


# --- cost: light model, prompt caching, billing-equivalent tokens --------------------------------

def _stub_client(responses, requests, fail_with_cache=False):
    import anthropic

    def create(**kwargs):
        requests.append(kwargs)
        if fail_with_cache and "cache_control" in str(kwargs):
            raise anthropic.BadRequestError("cache option refused", response=SimpleNamespace(
                status_code=400, headers={}, request=SimpleNamespace(method="POST", url="x")), body=None)
        return responses.pop(0)

    return SimpleNamespace(messages=SimpleNamespace(create=create))


def _response(**usage):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text="ok")], stop_reason="end_turn",
                           usage=SimpleNamespace(**usage))


def test_billing_equivalent_prices_cache_and_light_model_calls_in_standard_tokens(monkeypatch):
    from pmo_agents.config import settings
    from pmo_agents.llm_client import billing_equivalent
    assert billing_equivalent(None, 1000, 100) == (1000, 100)
    # cache: 2x to write, 0.1x to read
    assert billing_equivalent(None, 100, 10, cache_write=1000, cache_read=10_000) == (100 + 2000 + 1000, 10)
    # the light model at its price ratio ($1/$5 vs $2/$10)
    assert billing_equivalent(settings.anthropic_light_model, 1000, 100) == (500, 50)


def test_a_cached_call_asks_for_caching_and_records_what_it_really_cost():
    requests = []
    client = ClaudeClient(cache=True)
    client._client = _stub_client([_response(input_tokens=100, output_tokens=10, cache_creation_input_tokens=0,
                                             cache_read_input_tokens=5000)], requests)
    result = client.send("sys", [{"role": "user", "content": "hi"}], [{"name": "t", "input_schema": {}}])
    assert requests[0]["system"][0]["cache_control"]["type"] == "ephemeral"
    assert requests[0]["tools"][-1]["cache_control"]["type"] == "ephemeral"
    assert (result.input_tokens, result.cache_read_tokens) == (100 + 500, 5000)


def test_a_refused_cache_option_falls_back_to_the_plain_request():
    requests = []
    client = ClaudeClient(cache=True)
    client._client = _stub_client([_response(input_tokens=7, output_tokens=1)], requests, fail_with_cache=True)
    blocks = [{"type": "text", "text": "x", "cache_control": {"type": "ephemeral"}}]
    result = client.send("sys", [{"role": "user", "content": blocks}], [{"name": "t", "input_schema": {}}])
    assert result.input_tokens == 7
    assert requests[-1]["system"] == "sys" and "cache_control" not in str(requests[-1])


def test_choosing_a_model_keeps_one_set_of_counts():
    from pmo_agents.config import settings
    from pmo_agents.llm_client import for_model
    requests = []
    real = ClaudeClient()
    real._client = _stub_client([_response(input_tokens=1000, output_tokens=100)] * 2, requests)
    meter = CountingLLMClient(real)
    light = for_model(meter, settings.anthropic_light_model)
    light.send("s", [], [])
    meter.send("s", [], [])
    assert [r["model"] for r in requests] == [settings.anthropic_light_model, settings.anthropic_model]
    assert meter.usage == {"calls": 2, "input_tokens": 500 + 1000, "output_tokens": 50 + 100, "web_searches": 0,
                           "by_model": {f"anthropic:{settings.anthropic_light_model}": {"calls": 1, "input_tokens": 500, "output_tokens": 50},
                                        f"anthropic:{settings.anthropic_model}": {"calls": 1, "input_tokens": 1000, "output_tokens": 100}}}
    fake = _Scripted([])
    assert for_model(fake, "anything") is fake


def test_message_sorting_uses_the_light_model(pg_conn, org_id):
    from pmo_agents.config import settings
    from pmo_agents.entitlements import grant_entitlement
    from pmo_agents.project_signal_agent.agent import scan_inbox_for_project_signals

    asked = []

    class Picky:
        def with_model(self, model):
            asked.append(model)
            return _Scripted([_result()])

        def send(self, system, messages, tools):
            raise AssertionError("sorting should have asked for the light model")

    grant_entitlement(pg_conn, org_id, "project_signals")
    pg_conn.execute("INSERT INTO inbox_messages (org_id, source, body) VALUES (%s, 'email', 'Kickoff Monday.')", (org_id,))
    scan_inbox_for_project_signals(pg_conn, org_id, llm_client=Picky())
    assert asked == ["anthropic:" + settings.anthropic_light_model]
