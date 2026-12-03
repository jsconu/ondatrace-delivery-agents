"""A deployment can serve records/MCP without making paid inference or speech requests."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from pmo_agents.config import settings
from pmo_agents.llm_client import ClaudeClient
from pmo_agents.llm_router import OpenAIClient, RoutedClient
from pmo_agents.server_ai import ServerAIDisabledError, require_server_ai
from pmo_agents.voice.stt_client import DeepgramClient
from pmo_agents.voice.tts_client import ElevenLabsClient


def forbidden(*args, **kwargs):
    raise AssertionError("a disabled deployment must not contact a paid provider")


@pytest.fixture
def ai_off(monkeypatch):
    monkeypatch.setattr(settings, "server_ai_enabled", False)
    # Credentials being present must never override the explicit switch.
    monkeypatch.setattr(settings, "anthropic_api_key", "test-only")
    monkeypatch.setattr(settings, "openai_api_key", "test-only")


def test_cached_anthropic_client_and_clones_still_check_switch(ai_off):
    client = ClaudeClient()
    client._client = SimpleNamespace(messages=SimpleNamespace(create=forbidden))
    variants = [client, client.with_model("anthropic:test-model"), client.with_limits(4096, cache=True)]
    for variant in variants:
        with pytest.raises(ServerAIDisabledError):
            variant.send("system", [], [])


def test_openai_and_cloned_client_never_post(ai_off):
    client = OpenAIClient("test-model", post=forbidden)
    for variant in [client, client.with_limits(4096)]:
        with pytest.raises(ServerAIDisabledError):
            variant.send("system", [], [])


@pytest.mark.parametrize("model", ["anthropic:test-model", "openai:test-model"])
def test_routed_and_reconfigured_client_cannot_bypass_switch(ai_off, model):
    client = RoutedClient(model=model)
    for variant in [client, client.with_model(model), client.with_limits(4096, cache=True)]:
        with pytest.raises(ServerAIDisabledError):
            variant.send("system", [], [])


def test_speech_providers_never_open_http_client(ai_off, monkeypatch):
    import httpx
    monkeypatch.setattr(httpx, "Client", forbidden)
    with pytest.raises(ServerAIDisabledError):
        DeepgramClient().transcribe(b"audio", "audio/webm")
    with pytest.raises(ServerAIDisabledError):
        ElevenLabsClient().synthesize("help")


def test_background_allowance_and_web_budget_stop_before_database(ai_off):
    from pmo_agents.worker.limits import llm_call_allowance, skipped_for_limit
    from pmo_agents.llm_usage import check_on_demand_budget

    class NoDatabase:
        execute = forbidden

    assert llm_call_allowance(NoDatabase(), "org", datetime.now(timezone.utc)) == 0
    assert skipped_for_limit(NoDatabase(), "org") == {"skipped": "server_ai_disabled"}
    with pytest.raises(ServerAIDisabledError):
        check_on_demand_budget("org")


def test_pause_message_is_safe_and_other_exceptions_are_hidden(ai_off):
    from pmo_agents.llm_usage import ai_error_message
    with pytest.raises(ServerAIDisabledError) as caught:
        require_server_ai()
    assert "connected assistant" in ai_error_message(caught.value, "fallback")
    assert ai_error_message(RuntimeError("secret request body"), "fallback") == "fallback"


def test_enabled_setting_preserves_existing_provider_behavior(monkeypatch):
    monkeypatch.setattr(settings, "server_ai_enabled", True)
    called = []

    def post(*args, **kwargs):
        called.append(kwargs["json"])
        return SimpleNamespace(status_code=200, json=lambda: {"output": [], "usage": {}})

    require_server_ai()
    OpenAIClient("test-model", post=post).send("system", [], [])
    assert len(called) == 1

