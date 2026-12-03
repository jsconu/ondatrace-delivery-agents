import pytest

from pmo_agents.coaching.agent import CoachingInputError, coach
from pmo_agents.coaching.transcript import is_speaker, parse_turns, speaking_stats
from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result

TRANSCRIPT = (
    "[00:41:30] Leo Park: Given the SSO work, I don't want to launch on the 21st.\n"
    "[00:42:15] Leo Park: The 7th. I'll update the plan this week.\n"
    "[00:42:20] Maya Chen: And marketing?\n"
    "[00:42:22] Leo Park: I'll let them know.\n"
    "[00:42:26] Morgan Reyes: Great, sounds like we're aligned. Let's keep moving.\n"
    "[00:43:00] Morgan Reyes: What would have to be true for the 21st to hold?"
)


def _moment(quote, category="decisions", kind="try", context=None):
    args = {"category": category, "kind": kind, "quote": quote, "note": "Why it matters.", "try_instead": "Say this."}
    if context:
        args["context"] = context
    return args


def test_parses_common_transcript_shapes():
    vtt = "WEBVTT\n\n1\n00:00:01.000 --> 00:00:03.000\n<v Morgan Reyes>Let's start.</v>\n\n2\n00:00:04.000 --> 00:00:06.000\n<v Leo Park>Sure.</v>"
    assert [(t.speaker, t.text, t.at) for t in parse_turns(vtt)] == [
        ("Morgan Reyes", "Let's start.", "00:00:01"), ("Leo Park", "Sure.", "00:00:04")]
    headers = "Morgan Reyes   0:12\nLet's start.\n\nLeo Park   0:15\nSure, one thing\nfirst."
    assert [(t.speaker, t.text) for t in parse_turns(headers)] == [
        ("Morgan Reyes", "Let's start."), ("Leo Park", "Sure, one thing first.")]
    assert [t.at for t in parse_turns(TRANSCRIPT)][:2] == ["00:41:30", "00:42:15"]


def test_speaker_matching_and_stats():
    assert is_speaker("Morgan Reyes", "morgan") and is_speaker("Morgan", "Morgan Reyes")
    assert not is_speaker("Morgana", "Morgan")
    stats = speaking_stats(parse_turns(TRANSCRIPT), "Morgan")
    assert stats["turns"] == 2 and stats["questions"] == 1 and stats["people"] == 3
    assert 0 < stats["talk_share"] < 100


def test_coaching_keeps_only_quotes_from_the_persons_own_lines():
    llm = FakeLLMClient([
        tool_call_result([
            ("1", "add_moment", _moment("Great, sounds like we're aligned.", context="I'll let them know.")),
            ("2", "add_moment", _moment("I'll update the plan this week.")),        # Leo's words
            ("3", "add_moment", _moment("we are totally aligned")),                 # paraphrase
            ("4", "rate_category", {"category": "decisions", "score": 2, "reason": "No owner or date."}),
            ("5", "rate_category", {"category": "risk", "score": 4, "reason": "No moment for this."}),
            ("6", "finish_review", {"summary": "Good questions, loose closes.", "focus": "Close with an owner and a date."}),
        ]),
    ])

    result = coach("meeting", "Steering", TRANSCRIPT, llm, speaker_name="Morgan Reyes")

    [moment] = result.moments
    assert moment["quote"] == "Great, sounds like we're aligned."
    assert moment["context"] == "I'll let them know." and moment["at"] == "00:42:26"
    assert result.ratings == {"decisions": {"score": 2, "reason": "No owner or date."}}
    assert result.focus == "Close with an owner and a date."
    assert result.stats["turns"] == 2
    assert len(llm.sent_messages_log) == 1  # finish_review ended it: no second call


def test_rejected_quotes_are_explained_to_the_model():
    llm = FakeLLMClient([
        tool_call_result([("1", "add_moment", _moment("I'll update the plan this week."))]),
        tool_call_result([("2", "finish_review", {"summary": "s", "focus": "f"})]),
    ])
    result = coach("meeting", "", TRANSCRIPT, llm, speaker_name="Morgan")
    assert result.moments == [] and result.title == "Meeting"
    assert "own words verbatim" in str(llm.sent_messages_log[1])


def test_email_quotes_must_come_from_the_email():
    email = "Hi all, quick update. Also, there may be some timing questions on Portal SSO."
    llm = FakeLLMClient([tool_call_result([
        ("1", "add_moment", _moment("there may be some timing questions on Portal SSO", category="clarity")),
        ("2", "finish_review", {"summary": "s", "focus": "Lead with the risk."}),
    ])])
    result = coach("email", "Weekly update", email, llm)
    assert result.moments[0]["category"] == "clarity" and result.stats is None


@pytest.mark.parametrize("args, message", [
    (("meeting", "", "", None), "Paste the transcript"),
    (("meeting", "", TRANSCRIPT, None), "Add your name"),
    (("meeting", "", TRANSCRIPT, "Dana"), "Speakers found: Leo Park, Maya Chen, Morgan Reyes"),
    (("meeting", "", "just some notes with no speakers", "Morgan"), "Couldn't tell who said what"),
    (("fax", "", "text", None), "Choose a meeting"),
])
def test_input_that_cannot_be_coached(args, message):
    source_type, title, text, speaker = args
    with pytest.raises(CoachingInputError, match=message):
        coach(source_type, title, text, FakeLLMClient([]), speaker_name=speaker)


def test_stops_when_the_model_stops_calling_tools():
    llm = FakeLLMClient([text_result("Nothing to coach here.")])
    result = coach("chat", "Ping", "ok thanks", llm)
    assert result.moments == [] and result.finished is False


def test_a_cut_off_reply_is_retried_with_a_reminder():
    from pmo_agents.llm_client import LLMTurnResult
    cut_off = LLMTurnResult(text="", tool_calls=[], stop_reason="max_tokens", raw_content=[])
    llm = FakeLLMClient([
        cut_off,
        tool_call_result([
            ("1", "add_moment", _moment("Let's keep moving.")),
            ("2", "finish_review", {"summary": "s", "focus": "f"}),
        ]),
    ])
    result = coach("meeting", "", TRANSCRIPT, llm, speaker_name="Morgan")
    assert len(result.moments) == 1
    assert "cut off" in str(llm.sent_messages_log[1][0]["content"])
