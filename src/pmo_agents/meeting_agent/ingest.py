"""Turning an uploaded meeting transcript into plain "Speaker: words" text for the Meeting Agent.

Teams, Zoom and Google Meet all let a meeting's organizer download its transcript: Teams as .vtt or
.docx, Zoom as .vtt, Meet as a Google Doc (downloaded as .docx or .txt). This reads those formats;
tools.stage_meeting stores the text until the Meeting Agent has read it and then discards it.
"""

from __future__ import annotations

import io
import re

MAX_BYTES = 5 * 1024 * 1024
MAX_CHARS = 400_000

_TIMING = re.compile(r"^\s*\d{1,2}:\d{2}(:\d{2})?[.,]\d{3}\s+-->\s+\d{1,2}:\d{2}(:\d{2})?[.,]\d{3}")
_VOICE = re.compile(r"<v\s+([^>]+)>(.*?)(?:</v>|$)", re.DOTALL)
_TAG = re.compile(r"</?[^>]+>")


class TranscriptFileError(ValueError):
    """A plain-language reason the file couldn't be used."""


def vtt_to_text(vtt: str) -> str:
    """WebVTT cues to 'Speaker: words' lines, merging consecutive cues from the same speaker."""
    lines: list[str] = []
    block: list[str] = []

    def flush():
        cue = " ".join(block).strip()
        block.clear()
        if not cue:
            return
        voice = _VOICE.search(cue)
        speaker, words = (voice.group(1).strip(), voice.group(2)) if voice else (None, cue)
        words = _TAG.sub("", words).strip()
        if not speaker and ": " in words[:60]:
            speaker, words = (part.strip() for part in words.split(": ", 1))
        if not words:
            return
        if speaker and lines and lines[-1].startswith(f"{speaker}: "):
            lines[-1] += " " + words
        else:
            lines.append(f"{speaker}: {words}" if speaker else words)

    in_cue = False
    for raw in vtt.splitlines():
        line = raw.strip()
        if not line:
            flush()
            in_cue = False
        elif _TIMING.match(line):
            in_cue = True
        elif in_cue:
            block.append(line)
    flush()
    return "\n".join(lines)


def transcript_text(filename: str, data: bytes) -> str:
    if len(data) > MAX_BYTES:
        raise TranscriptFileError("That file is over 5 MB. Upload a shorter transcript, or paste the text.")
    name = (filename or "").lower()
    try:
        if name.endswith(".vtt"):
            text = vtt_to_text(data.decode("utf-8-sig", errors="replace"))
        elif name.endswith(".docx"):
            import docx
            text = "\n".join(p.text for p in docx.Document(io.BytesIO(data)).paragraphs if p.text.strip())
        elif name.endswith((".txt", ".md")):
            text = data.decode("utf-8-sig", errors="replace")
        else:
            raise TranscriptFileError("Upload a .vtt, .docx or .txt transcript, or paste the text.")
    except TranscriptFileError:
        raise
    except Exception as exc:  # noqa: BLE001 -- a malformed file is a message for the person, not a 500
        raise TranscriptFileError("Ondatrace couldn't read that file. Try another format, or paste the text.") from exc
    text = text.strip()
    if not text:
        raise TranscriptFileError("That file didn't contain any transcript text.")
    if len(text)>MAX_CHARS:
        raise TranscriptFileError("That transcript is over 400,000 characters. Upload a shorter transcript; no text was saved.")
    return text
