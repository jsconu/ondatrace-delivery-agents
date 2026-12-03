"""Drives the real /orgs/{org_id}/intake/.../voice/turn routes via plain TestClient.post(...,
files=...) calls -- mirrors tests/webapp/test_help_voice_routes.py's exact shape (turn-based, so
an ordinary synchronous route through the same `client` fixture every other webapp test uses).
"""

from __future__ import annotations

import pytest

from pmo_agents.entitlements import grant_entitlement
from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result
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
    fake_stt = FakeSTTClient("we need a new reporting tool")
    fake_tts = FakeTTSClient(b"scripted-audio-bytes")

    app.dependency_overrides[get_stt_client] = lambda: fake_stt
    app.dependency_overrides[get_tts_client] = lambda: fake_tts
    yield client, fake_stt, fake_tts
    del app.dependency_overrides[get_stt_client]
    del app.dependency_overrides[get_tts_client]


def _script(results):
    app.dependency_overrides[get_llm_client] = lambda: FakeLLMClient(results)


def test_starting_a_new_project_by_voice_creates_a_project_and_returns_audio(voice_overrides, pg_conn, org_id):
    client, fake_stt, fake_tts = voice_overrides
    grant_entitlement(pg_conn, org_id, "intake")
    _script([text_result("Thanks! What would you like to name this project?")])

    response = client.post(
        f"/orgs/{org_id}/intake/new/voice/turn",
        files={"audio": ("recording.webm", b"fake-audio-bytes", "audio/webm")},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["transcript"] == "we need a new reporting tool"
    assert data["reply_text"] == "Thanks! What would you like to name this project?"
    assert data["audio_base64"] is not None
    assert data["is_finalized"] is False
    assert data["error"] is None
    project_id = data["project_id"]
    assert project_id
    assert fake_stt.calls == [(b"fake-audio-bytes", "audio/webm")]
    assert fake_tts.synthesized_texts == ["Thanks! What would you like to name this project?"]

    # The GET page for that new project's voice conversation renders correctly too.
    page = client.get(f"/orgs/{org_id}/intake/{project_id}/voice")
    assert page.status_code == 200
    assert "Talk to Help" not in page.text  # sanity: not accidentally reusing the Help template


def test_continuing_an_existing_session_by_voice_keeps_the_same_project(voice_overrides, pg_conn, org_id):
    client, fake_stt, fake_tts = voice_overrides
    grant_entitlement(pg_conn, org_id, "intake")
    _script([text_result("Got it, who is the sponsor?")])
    first = client.post(
        f"/orgs/{org_id}/intake/new/voice/turn",
        files={"audio": ("recording.webm", b"fake-audio-bytes", "audio/webm")},
    )
    project_id = first.json()["project_id"]

    fake_stt.scripted_transcript = "call it reports hub"
    _script([text_result("Great, and who is the sponsor?")])
    second = client.post(
        f"/orgs/{org_id}/intake/{project_id}/voice/turn",
        files={"audio": ("recording.webm", b"more-audio", "audio/webm")},
    )

    assert second.status_code == 200
    data = second.json()
    assert data["project_id"] == project_id
    assert data["reply_text"] == "Great, and who is the sponsor?"


def test_finalizing_by_voice_sets_is_finalized_and_project_id(voice_overrides, pg_conn, org_id):
    client, fake_stt, fake_tts = voice_overrides
    grant_entitlement(pg_conn, org_id, "intake")
    _script([text_result("Sounds good, let's get started.")])
    first = client.post(
        f"/orgs/{org_id}/intake/new/voice/turn",
        files={"audio": ("recording.webm", b"fake-audio-bytes", "audio/webm")},
    )
    project_id = first.json()["project_id"]

    _script([
        tool_call_result([
            ("c1", "save_charter_draft", {"fields": {
                "project_name": {"value": "Reports Hub", "confidence": "confirmed"},
                "sponsor": {"value": "Jane Doe", "confidence": "confirmed"},
                "problem_statement": {"value": "Manual reporting is slow", "confidence": "confirmed"},
                "target_completion_date": {"value": "Q3 2026", "confidence": "confirmed"},
                "objectives": {"items": [{"text": "Automate reporting", "confidence": "confirmed"}]},
                "success_criteria": {"items": [{"text": "Reports auto-generate", "confidence": "confirmed"}]},
                "scope_in": {"items": [{"text": "Reporting dashboard", "confidence": "confirmed"}]},
            }}),
            ("c2", "finalize_charter", {}),
        ]),
        text_result("All set, charter finalized!"),
    ])
    fake_stt.scripted_transcript = "that is everything, finalize it"
    second = client.post(
        f"/orgs/{org_id}/intake/{project_id}/voice/turn",
        files={"audio": ("recording.webm", b"more-audio", "audio/webm")},
    )

    assert second.status_code == 200
    data = second.json()
    assert data["is_finalized"] is True
    assert data["project_id"] == project_id

    # The GET page now shows the finalized banner and renders no recording controls at all.
    page = client.get(f"/orgs/{org_id}/intake/{project_id}/voice")
    assert page.status_code == 200
    assert "Charter confirmed" in page.text
    assert 'id="voice-record"' not in page.text


def test_voice_turn_empty_transcript_returns_graceful_error_and_never_calls_the_llm(voice_overrides, org_id):
    client, fake_stt, fake_tts = voice_overrides
    fake_stt.scripted_transcript = ""

    response = client.post(
        f"/orgs/{org_id}/intake/new/voice/turn",
        files={"audio": ("recording.webm", b"silence", "audio/webm")},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["error"] == "Didn't catch that -- try again."
    assert data["audio_base64"] is None
    assert fake_tts.synthesized_texts == []


def test_voice_turn_without_entitlement_returns_graceful_error(voice_overrides, org_id):
    client, fake_stt, fake_tts = voice_overrides

    response = client.post(
        f"/orgs/{org_id}/intake/new/voice/turn",
        files={"audio": ("recording.webm", b"fake-audio-bytes", "audio/webm")},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["error"]
    assert data["project_id"] is None
    assert fake_tts.synthesized_texts == []


def test_voice_turn_with_a_bogus_project_id_returns_graceful_error_not_a_404(voice_overrides, org_id, pg_conn):
    client, fake_stt, fake_tts = voice_overrides
    grant_entitlement(pg_conn, org_id, "intake")

    response = client.post(
        f"/orgs/{org_id}/intake/00000000-0000-0000-0000-000000000000/voice/turn",
        files={"audio": ("recording.webm", b"fake-audio-bytes", "audio/webm")},
    )

    assert response.status_code == 200
    data = response.json()
    assert "no intake session found" in data["error"]


def test_voice_turn_stt_failure_returns_graceful_error_not_a_500(client, org_id, pg_conn):
    grant_entitlement(pg_conn, org_id, "intake")

    class RaisingSTT:
        def transcribe(self, audio_bytes: bytes, content_type: str) -> str:
            raise RuntimeError("Deepgram auth failed")

    fake_llm = FakeLLMClient([])  # must never be reached
    app.dependency_overrides[get_stt_client] = lambda: RaisingSTT()
    app.dependency_overrides[get_llm_client] = lambda: fake_llm
    try:
        response = client.post(
            f"/orgs/{org_id}/intake/new/voice/turn",
            files={"audio": ("recording.webm", b"fake-audio-bytes", "audio/webm")},
        )
    finally:
        del app.dependency_overrides[get_stt_client]
        del app.dependency_overrides[get_llm_client]

    assert response.status_code == 200
    data = response.json()
    assert data["audio_base64"] is None
    assert "temporarily unavailable" in data["error"]


def test_voice_turn_tts_failure_returns_graceful_error_not_a_500(voice_overrides, org_id, pg_conn):
    client, fake_stt, _fake_tts = voice_overrides
    grant_entitlement(pg_conn, org_id, "intake")
    _script([text_result("Thanks! What would you like to name this project?")])

    class RaisingTTS:
        def synthesize(self, text: str) -> bytes:
            raise RuntimeError("ElevenLabs auth failed")

    app.dependency_overrides[get_tts_client] = lambda: RaisingTTS()

    response = client.post(
        f"/orgs/{org_id}/intake/new/voice/turn",
        files={"audio": ("recording.webm", b"fake-audio-bytes", "audio/webm")},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["audio_base64"] is None
    assert "temporarily unavailable" in data["error"]


def test_voice_turn_unauthenticated_redirects_to_login(anon_client, org_id):
    response = anon_client.post(
        f"/orgs/{org_id}/intake/new/voice/turn",
        files={"audio": ("recording.webm", b"fake-audio-bytes", "audio/webm")},
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")


def test_voice_page_for_a_bogus_project_id_404s(client, org_id):
    response = client.get(f"/orgs/{org_id}/intake/00000000-0000-0000-0000-000000000000/voice")
    assert response.status_code == 404
