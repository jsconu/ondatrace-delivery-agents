"""Turn a pasted meeting transcript into who-said-what turns, and measure how one person spoke.

Accepts the common shapes people paste:
- WebVTT from Teams or Zoom ("00:01:02.000 --> 00:01:05.000" then "<v Name>text</v>" or "Name: text");
- one turn per line: "Name: text", "[00:12:02] Name: text" or "00:12:02 Name: text";
- a speaker header line ("Name  0:12", "[Name] 00:12:02") followed by what they said.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_TS = r"\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?"
_NAME = r"[A-Za-z][\w .,'()-]{0,60}?"
_VTT_CUE = re.compile(rf"^({_TS})\s*-->\s*{_TS}")
_VTT_VOICE = re.compile(r"^<v\s+([^>]+)>(.*?)(?:</v>)?$")
_LINE = re.compile(rf"^(?:\[?({_TS})\]?\s+)?({_NAME}):\s+(.+)$")
_HEADER = re.compile(rf"^\[?({_NAME})\]?\s+\(?({_TS})\)?$")


@dataclass
class Turn:
    speaker: str
    text: str
    at: str | None = None


def _clean_ts(ts: str | None) -> str | None:
    return ts.split(".")[0] if ts else None


def parse_turns(text: str) -> list[Turn]:
    lines = [l.strip() for l in (text or "").replace("\r\n", "\n").split("\n")]
    turns: list[Turn] = []
    cue_at: str | None = None
    header: Turn | None = None

    def add(speaker: str, said: str, at: str | None) -> None:
        speaker, said = speaker.strip(), said.strip()
        if not said:
            return
        if turns and turns[-1].speaker == speaker and at is None:
            turns[-1].text += " " + said
        else:
            turns.append(Turn(speaker, said, _clean_ts(at)))

    for line in lines:
        if not line or line.upper() == "WEBVTT" or line.isdigit():
            continue
        cue = _VTT_CUE.match(line)
        if cue:
            cue_at, header = cue.group(1), None
            continue
        voice = _VTT_VOICE.match(line)
        if voice:
            add(voice.group(1), voice.group(2), cue_at)
            cue_at = None
            continue
        said = _LINE.match(line)
        if said:
            add(said.group(2), said.group(3), said.group(1) or cue_at)
            cue_at, header = None, None
            continue
        head = _HEADER.match(line)
        if head:
            header = Turn(head.group(1).strip(), "", _clean_ts(head.group(2)))
            continue
        if header is not None:
            if header.text:
                header.text += " " + line
            else:
                header.text = line
                turns.append(header)
            continue
        if turns:
            turns[-1].text += " " + line
    return [t for t in turns if t.text]


def _norm_name(name: str) -> str:
    return " ".join(re.sub(r"[^\w ]", " ", name.lower()).split())


def is_speaker(turn_speaker: str, person: str) -> bool:
    """'Morgan' matches 'Morgan Reyes' and the other way round; case and punctuation are ignored."""
    a, b = _norm_name(turn_speaker), _norm_name(person)
    if not a or not b:
        return False
    return a == b or a.startswith(b + " ") or b.startswith(a + " ")


def speakers(turns: list[Turn]) -> list[str]:
    seen: list[str] = []
    for t in turns:
        if t.speaker not in seen:
            seen.append(t.speaker)
    return seen


def speaking_stats(turns: list[Turn], person: str) -> dict:
    """How `person` spoke: share of the words said, turns taken, questions asked, and the longest
    stretch without handing over. Only what the transcript's words show."""
    words = lambda t: len(t.text.split())  # noqa: E731
    total = sum(words(t) for t in turns) or 1
    mine = [t for t in turns if is_speaker(t.speaker, person)]
    return {
        "talk_share": round(100 * sum(words(t) for t in mine) / total),
        "turns": len(mine),
        "questions": sum(t.text.count("?") for t in mine),
        "longest_turn_words": max((words(t) for t in mine), default=0),
        "people": len(speakers(turns)),
    }
