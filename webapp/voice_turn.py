"""The turn pipeline shared by every voice front-end (Help's, Intake's): audio in, speech-to-text,
a caller-supplied reply step, text-to-speech, JSON out. What differs between front-ends is only
the reply step (which agent to call) and a few extra response fields, so that is all the caller
supplies.

Every failure funnels into the same 200-status {"error": "..."} JSON shape rather than a raw
4xx/5xx: the voice JS clients only ever check `data.error`, never response.ok. That includes a
speech-to-text or text-to-speech vendor failure (a bad or missing API key, a vendor outage),
which used to surface as an unhandled 500.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Callable

from fastapi import UploadFile

from pmo_agents.voice.stt_client import SpeechToTextClient
from pmo_agents.voice.tts_client import TextToSpeechClient
from pmo_agents.llm_usage import AIUsageLimitError

NOT_UNDERSTOOD_MESSAGE = "Didn't catch that -- try again."


@dataclass(frozen=True)
class VoiceReply:
    """What the reply step produced: the text to speak, plus extra response fields (Intake's
    project_id and is_finalized, say) that the client needs alongside it."""

    text: str
    extra: dict = field(default_factory=dict)


class VoiceTurnError(Exception):
    """An expected failure of the reply step, worded for the user. Any OTHER exception from the
    reply step is not caught here and propagates, so a front-end decides which failures are
    expected by raising this."""


def run_voice_turn(
    audio: UploadFile, stt: SpeechToTextClient, tts: TextToSpeechClient,
    respond: Callable[[str], VoiceReply], unavailable_message: str, extra_defaults: dict | None = None,
) -> dict:
    """`extra_defaults` are the extra response fields to return when there is no reply to take them
    from (Intake's current project_id, say); a successful reply's own `extra` overrides them, and
    is kept even if text-to-speech then fails, so a project created this turn is never lost."""
    defaults = {"transcript": "", "reply_text": "", "audio_base64": None, **(extra_defaults or {})}

    def failure(error: str, transcript: str = "", **extra) -> dict:
        return {**defaults, "transcript": transcript, **extra, "error": error}

    try:
        transcript = stt.transcribe(audio.file.read(), audio.content_type or "audio/webm")
    except Exception:  # noqa: BLE001 -- a vendor/network failure must never surface as a raw 500
        return failure(unavailable_message)

    if not transcript.strip():
        # A real, expected case (silence or unintelligible audio), not an error worth escalating;
        # the reply step is never called on empty input.
        return failure(NOT_UNDERSTOOD_MESSAGE)

    try:
        reply = respond(transcript)
    except (VoiceTurnError, AIUsageLimitError) as exc:
        return failure(str(exc), transcript)

    audio_reply = b""
    if reply.text.strip():
        try:
            audio_reply = tts.synthesize(reply.text)
        except Exception:  # noqa: BLE001
            return failure(unavailable_message, **reply.extra)

    return {
        **defaults,
        "transcript": transcript,
        "reply_text": reply.text,
        "audio_base64": base64.b64encode(audio_reply).decode("ascii") if audio_reply else None,
        **reply.extra,
        "error": None,
    }
