"""Unit tests for the pipeline shared by the Help and Intake voice routes (webapp/voice_turn.py).
The routes' own tests (test_help_voice_routes.py, test_intake_voice_routes.py) cover the wiring;
these pin the pipeline's own rules, including the one that has no route-level test: a project
created by the reply step is not lost if text-to-speech then fails."""

import base64
import io

import pytest

from tests.fixtures.voice_fixtures import FakeSTTClient, FakeTTSClient
from webapp.voice_turn import NOT_UNDERSTOOD_MESSAGE, VoiceReply, VoiceTurnError, run_voice_turn

UNAVAILABLE = "Voice is temporarily unavailable."


class _Audio:
    def __init__(self, content_type="audio/webm"):
        self.file = io.BytesIO(b"raw-audio")
        self.content_type = content_type


class _FailingSTT:
    def transcribe(self, audio_bytes, content_type):
        raise RuntimeError("deepgram is down")


class _FailingTTS:
    def synthesize(self, text):
        raise RuntimeError("elevenlabs is down")


def _run(stt, tts, respond, extra_defaults=None):
    return run_voice_turn(_Audio(), stt, tts, respond, UNAVAILABLE, extra_defaults)


def test_a_successful_turn_returns_the_transcript_reply_audio_and_extras():
    result = _run(
        FakeSTTClient("hello"), FakeTTSClient(b"mp3"),
        lambda transcript: VoiceReply(f"you said {transcript}", {"project_id": "p1"}),
        extra_defaults={"project_id": None},
    )

    assert result == {
        "transcript": "hello", "reply_text": "you said hello",
        "audio_base64": base64.b64encode(b"mp3").decode(), "project_id": "p1", "error": None,
    }


def test_a_blank_transcript_never_calls_the_reply_step():
    calls = []
    result = _run(FakeSTTClient("   "), FakeTTSClient(), lambda t: calls.append(t) or VoiceReply("x"))

    assert result["error"] == NOT_UNDERSTOOD_MESSAGE
    assert calls == []


def test_a_speech_to_text_failure_becomes_the_unavailable_error_not_an_exception():
    result = _run(_FailingSTT(), FakeTTSClient(), lambda t: VoiceReply("x"), {"project_id": "p0"})

    assert result["error"] == UNAVAILABLE
    assert result["project_id"] == "p0"  # the defaults still apply


def test_an_expected_reply_failure_is_reported_with_the_transcript():
    def respond(transcript):
        raise VoiceTurnError("not entitled")

    result = _run(FakeSTTClient("hello"), FakeTTSClient(), respond)

    assert (result["error"], result["transcript"], result["reply_text"]) == ("not entitled", "hello", "")


def test_an_unexpected_reply_failure_is_not_swallowed():
    def respond(transcript):
        raise KeyError("a genuine bug")

    with pytest.raises(KeyError):
        _run(FakeSTTClient("hello"), FakeTTSClient(), respond)


def test_a_text_to_speech_failure_keeps_what_the_reply_step_produced():
    """Intake creates the project during the reply step. Losing its id because the voice failed
    would make the next turn start a second project."""
    result = _run(
        FakeSTTClient("hello"), _FailingTTS(),
        lambda t: VoiceReply("hi", {"project_id": "new-project", "is_finalized": False}),
        extra_defaults={"project_id": None, "is_finalized": False},
    )

    assert result["error"] == UNAVAILABLE
    assert result["project_id"] == "new-project"
