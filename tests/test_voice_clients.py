"""Confirms FakeSTTClient/FakeTTSClient behave as scripted -- trivial, but matches this project's
habit of a small dedicated test even for simple fixtures used elsewhere."""

from __future__ import annotations

from tests.fixtures.voice_fixtures import FakeSTTClient, FakeTTSClient


def test_fake_stt_client_returns_scripted_transcript_and_records_call():
    fake = FakeSTTClient("how do I close a project")
    result = fake.transcribe(b"raw-audio-bytes", "audio/webm")
    assert result == "how do I close a project"
    assert fake.calls == [(b"raw-audio-bytes", "audio/webm")]


def test_fake_tts_client_returns_scripted_audio_and_records_text():
    fake = FakeTTSClient(b"scripted-audio")
    result = fake.synthesize("Use the Close Project button.")
    assert result == b"scripted-audio"
    assert fake.synthesized_texts == ["Use the Close Project button."]


def test_fake_tts_client_default_audio_bytes():
    fake = FakeTTSClient()
    assert fake.synthesize("hello") == b"fake-mp3-bytes"
