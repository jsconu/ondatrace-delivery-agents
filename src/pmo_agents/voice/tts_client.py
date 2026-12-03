"""The only module that talks to ElevenLabs (Phase 42, turn-based) -- mirrors stt_client.py's /
billing/stripe_client.py's exact seam pattern.

Uses ElevenLabs' plain (non-streaming) text-to-speech endpoint -- the complete reply text is
already known before this is called (run_help_turn returns one blocking, complete reply), so
there's no benefit to a streaming response here; a single request/response call is simpler and
correct for the turn-based design.
"""

from __future__ import annotations

from typing import Protocol

import httpx

from pmo_agents.config import settings
from pmo_agents.server_ai import require_server_ai

# Lower latency than ElevenLabs' default eleven_multilingual_v2 model. Confirmed against
# ElevenLabs' docs directly (2026-09-04).
_MODEL_ID = "eleven_turbo_v2_5"


class TextToSpeechClient(Protocol):
    def synthesize(self, text: str) -> bytes: ...


class ElevenLabsClient:
    """POSTs to ElevenLabs' plain text-to-speech endpoint and returns the complete audio (mp3,
    the default output_format) in one response body."""

    def synthesize(self, text: str) -> bytes:
        require_server_ai()
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{settings.elevenlabs_voice_id}"
        headers = {"xi-api-key": settings.elevenlabs_api_key or "", "Content-Type": "application/json"}
        payload = {"text": text, "model_id": _MODEL_ID}
        with httpx.Client(timeout=30.0) as client:
            response = client.post(url, headers=headers, json=payload)
        response.raise_for_status()
        return response.content
