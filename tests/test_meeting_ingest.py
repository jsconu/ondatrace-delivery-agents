import pytest

from pmo_agents.meeting_agent.ingest import TranscriptFileError, transcript_text, vtt_to_text

TEAMS_VTT = """WEBVTT

a1b2c3/12-0
00:00:01.000 --> 00:00:04.000
<v Morgan Reyes>Let's start with the go-live date.</v>

a1b2c3/13-0
00:00:04.500 --> 00:00:06.000
<v Morgan Reyes>Nina, where are we?</v>

a1b2c3/14-0
00:00:06.500 --> 00:00:09.000
<v Leo Park>I don't want to launch on the 21st.</v>
"""

ZOOM_VTT = """WEBVTT

1
00:00:01.000 --> 00:00:03.000
Ana Silva: Billing cutover moves to November.
"""


def test_teams_vtt_becomes_speaker_lines_merging_the_same_speaker():
    assert vtt_to_text(TEAMS_VTT) == (
        "Morgan Reyes: Let's start with the go-live date. Nina, where are we?\n"
        "Leo Park: I don't want to launch on the 21st."
    )


def test_zoom_vtt_keeps_its_inline_speaker():
    assert vtt_to_text(ZOOM_VTT) == "Ana Silva: Billing cutover moves to November."


def test_unsupported_and_empty_files_get_a_plain_message():
    with pytest.raises(TranscriptFileError, match="Upload a .vtt"):
        transcript_text("meeting.mp4", b"x")
    with pytest.raises(TranscriptFileError, match="didn't contain"):
        transcript_text("empty.txt", b"   ")


def test_character_limit_rejects_a_decoded_file_without_losing_its_tail():
    from pmo_agents.meeting_agent.ingest import MAX_CHARS
    with pytest.raises(TranscriptFileError,match="over 400,000"):
        transcript_text("too-long.txt",("x"*MAX_CHARS+"The tail corrects the earlier date.").encode())
