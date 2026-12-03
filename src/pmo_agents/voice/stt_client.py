"""The only module that talks to Deepgram (Phase 42, turn-based) -- mirrors billing/stripe_client.py's
exact Protocol-based seam: everything downstream (the webapp route) depends only on the
SpeechToTextClient protocol, so tests substitute a fake without ever making a real HTTP call.

Uses Deepgram's pre-recorded (batch) endpoint, not the real-time streaming one -- a plain,
synchronous POST of one complete audio file, matching the turn-based (record-a-full-utterance,
then transcribe) design this phase settled on instead of a persistent streaming connection.
"""

from __future__ import annotations

from typing import Protocol

import httpx

from pmo_agents.config import settings
from pmo_agents.server_ai import require_server_ai

# Confirmed against Deepgram's pre-recorded transcription docs directly (2026-09-04), not from
# memory -- re-verify against current docs if this stops working, since vendor APIs can drift.
_DEEPGRAM_URL = "https://api.deepgram.com/v1/listen"
_QUERY_PARAMS = {"model": "nova-3", "smart_format": "true", "punctuate": "true"}


class SpeechToTextClient(Protocol):
    def transcribe(self, audio_bytes: bytes, content_type: str) -> str: ...


class DeepgramClient:
    """POSTs the complete audio file to Deepgram's pre-recorded endpoint. content_type is passed
    through as-is (whatever the browser's MediaRecorder produced, e.g. "audio/webm") rather than
    assumed -- Deepgram's pre-recorded endpoint detects the container format from Content-Type."""

    def transcribe(self, audio_bytes: bytes, content_type: str) -> str:
        require_server_ai()
        headers = {
            "Authorization": f"Token {settings.deepgram_api_key}",
            "Content-Type": content_type,
        }
        with httpx.Client(timeout=30.0) as client:
            response = client.post(_DEEPGRAM_URL, params=_QUERY_PARAMS, headers=headers, content=audio_bytes)
        response.raise_for_status()
        data = response.json()
        alternatives = data.get("results", {}).get("channels", [{}])[0].get("alternatives", [])
        # No alternatives is a real, expected case (silence/unintelligible audio), not an error --
        # the caller treats an empty transcript as "didn't catch that," never as a failure.
        return alternatives[0].get("transcript", "") if alternatives else ""
