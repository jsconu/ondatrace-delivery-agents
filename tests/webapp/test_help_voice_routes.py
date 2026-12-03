"""Drives the real /help/voice/turn route via a plain TestClient.post(..., files=...) call --
turn-based (Phase 42 revision) means this is an ordinary synchronous route, so it uses the exact
same `client` fixture (get_db -> pg_conn override) every other webapp test in this suite already
uses -- no special no-commit proxy needed, unlike the realtime design this replaced.
"""

from __future__ import annotations

import pytest

from pmo_agents.help_agent.session import fetch_transcript
from tests.fixtures.personas import FakeLLMClient, text_result
from tests.fixtures.voice_fixtures import FakeSTTClient, FakeTTSClient
from webapp.deps import get_llm_client, get_stt_client, get_tts_client
from webapp.main import app


@pytest.fixture(autouse=True)
def _voice_on(monkeypatch):
    """Voice is off in this version by default; these tests cover the voice code kept for later."""
    from pmo_agents.config import settings
    monkeypatch.setattr(settings, "voice_enabled", True)


@pytest.fixture()
def voice_overrides(client):
    fake_stt = FakeSTTClient("how do I close a project")
    fake_tts = FakeTTSClient(b"scripted-audio-bytes")
    fake_llm = FakeLLMClient([text_result("Use the Close Project button on its detail page.")])

    app.dependency_overrides[get_stt_client] = lambda: fake_stt
    app.dependency_overrides[get_tts_client] = lambda: fake_tts
    app.dependency_overrides[get_llm_client] = lambda: fake_llm
    yield client, fake_stt, fake_tts
    del app.dependency_overrides[get_stt_client]
    del app.dependency_overrides[get_tts_client]
    del app.dependency_overrides[get_llm_client]


def test_voice_turn_persists_and_returns_transcript_reply_and_audio(voice_overrides, pg_conn, test_user):
    client, fake_stt, fake_tts = voice_overrides

    response = client.post(
        "/help/voice/turn",
        files={"audio": ("recording.webm", b"fake-audio-bytes", "audio/webm")},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["transcript"] == "how do I close a project"
    assert data["reply_text"] == "Use the Close Project button on its detail page."
    assert data["audio_base64"] is not None
    assert data["error"] is None
    assert fake_stt.calls == [(b"fake-audio-bytes", "audio/webm")]
    assert fake_tts.synthesized_texts == ["Use the Close Project button on its detail page."]

    transcript = fetch_transcript(pg_conn, test_user["id"])
    user_messages = [m for m in transcript if m.get("role") == "user"]
    assert any(m.get("content") == "how do I close a project" for m in user_messages)


def test_voice_turn_empty_transcript_returns_graceful_error_and_never_calls_run_help_turn(voice_overrides):
    client, fake_stt, fake_tts = voice_overrides
    fake_stt.scripted_transcript = ""

    response = client.post(
        "/help/voice/turn",
        files={"audio": ("recording.webm", b"silence", "audio/webm")},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["error"] == "Didn't catch that -- try again."
    assert data["audio_base64"] is None
    assert fake_tts.synthesized_texts == []  # run_help_turn/synthesize never reached


def test_voice_turn_stt_failure_returns_graceful_error_not_a_500(client):
    """Found for real during manual browser verification: a blank/invalid DEEPGRAM_API_KEY made
    the real DeepgramClient raise httpx.HTTPStatusError, which used to crash the route with a raw
    500 instead of failing gracefully."""

    class RaisingSTT:
        def transcribe(self, audio_bytes: bytes, content_type: str) -> str:
            raise RuntimeError("Deepgram auth failed")

    fake_llm = FakeLLMClient([])  # must never be reached
    app.dependency_overrides[get_stt_client] = lambda: RaisingSTT()
    app.dependency_overrides[get_llm_client] = lambda: fake_llm
    try:
        response = client.post(
            "/help/voice/turn",
            files={"audio": ("recording.webm", b"fake-audio-bytes", "audio/webm")},
        )
    finally:
        del app.dependency_overrides[get_stt_client]
        del app.dependency_overrides[get_llm_client]

    assert response.status_code == 200
    data = response.json()
    assert data["audio_base64"] is None
    assert "temporarily unavailable" in data["error"]


def test_voice_turn_tts_failure_returns_graceful_error_not_a_500(voice_overrides):
    client, fake_stt, _fake_tts = voice_overrides

    class RaisingTTS:
        def synthesize(self, text: str) -> bytes:
            raise RuntimeError("ElevenLabs auth failed")

    app.dependency_overrides[get_tts_client] = lambda: RaisingTTS()

    response = client.post(
        "/help/voice/turn",
        files={"audio": ("recording.webm", b"fake-audio-bytes", "audio/webm")},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["audio_base64"] is None
    assert "temporarily unavailable" in data["error"]


def test_voice_turn_unauthenticated_redirects_to_login(anon_client):
    response = anon_client.post(
        "/help/voice/turn",
        files={"audio": ("recording.webm", b"fake-audio-bytes", "audio/webm")},
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")

@pytest.mark.parametrize("setting,value,status", [
    ("support_self_service_only", True, 409), ("server_ai_enabled", False, 404),
])
def test_self_service_help_blocks_paid_voice(voice_overrides, monkeypatch, setting, value, status):
    from pmo_agents.config import settings
    monkeypatch.setattr(settings, setting, value)
    client, stt, tts = voice_overrides
    response = client.post("/help/voice/turn",
                           files={"audio": ("recording.webm", b"fake", "audio/webm")})
    assert response.status_code == status
    assert stt.calls == []
    assert tts.synthesized_texts == []
