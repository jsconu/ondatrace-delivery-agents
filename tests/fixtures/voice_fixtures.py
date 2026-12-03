"""FakeSTTClient / FakeTTSClient -- mirror FakeStripeClient's role: scripted, in-memory stand-ins
for Deepgram/ElevenLabs so the webapp route's own logic is testable without any real HTTP call.
Turn-based (Phase 42 revision) means both are now plain synchronous calls, not async generators --
trivially simple compared to the realtime design's PAUSE-coordinated fakes.
"""

from __future__ import annotations


class FakeSTTClient:
    def __init__(self, scripted_transcript: str):
        self.scripted_transcript = scripted_transcript
        self.calls: list[tuple[bytes, str]] = []

    def transcribe(self, audio_bytes: bytes, content_type: str) -> str:
        self.calls.append((audio_bytes, content_type))
        return self.scripted_transcript


class FakeTTSClient:
    def __init__(self, scripted_audio_bytes: bytes = b"fake-mp3-bytes"):
        self.scripted_audio_bytes = scripted_audio_bytes
        self.synthesized_texts: list[str] = []

    def synthesize(self, text: str) -> bytes:
        self.synthesized_texts.append(text)
        return self.scripted_audio_bytes
