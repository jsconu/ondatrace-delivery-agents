"""Meeting Agent project attribution -- the deterministic cascade and transcript chunking. Pure
functions, no DB, no LLM."""

from pmo_agents.evidence_extraction.agent import chunk_text as chunk_transcript
from pmo_agents.meeting_agent.attribution import attribute_deterministically, score_projects_by_attendees

ATLAS = {"id": "p-atlas", "project_name": "Atlas Billing Migration"}
BEACON = {"id": "p-beacon", "project_name": "Beacon Mobile Launch"}
PROJECTS = [ATLAS, BEACON]


def _stakeholder(name, email=None):
    return {"name": name, "contact_info": {"email": email} if email else {}}


def test_a_single_project_with_overlapping_attendees_is_attributed_by_attendees():
    stakeholders = {"p-atlas": [_stakeholder("Dana Reyes", "dana@acme.com")], "p-beacon": []}

    result = attribute_deterministically(
        "Weekly sync", [{"name": "Dana Reyes", "email": "Dana@Acme.com"}], PROJECTS, stakeholders,
    )

    assert (result.project_id, result.method) == ("p-atlas", "attendees")


def test_attendees_shared_by_two_projects_are_settled_by_a_clearly_better_title_match():
    shared = _stakeholder("Dana Reyes", "dana@acme.com")
    stakeholders = {"p-atlas": [shared], "p-beacon": [shared]}

    result = attribute_deterministically(
        "Atlas Billing Migration standup", [{"email": "dana@acme.com"}], PROJECTS, stakeholders,
    )

    assert (result.project_id, result.method) == ("p-atlas", "title")


def test_shared_attendees_and_an_uninformative_title_hand_both_projects_to_the_llm():
    shared = _stakeholder("Dana Reyes", "dana@acme.com")
    stakeholders = {"p-atlas": [shared], "p-beacon": [shared]}

    result = attribute_deterministically("Sync", [{"email": "dana@acme.com"}], PROJECTS, stakeholders)

    assert result.project_id is None
    assert {p["id"] for p in result.candidates} == {"p-atlas", "p-beacon"}


def test_a_matching_title_with_no_attendee_overlap_never_resolves_on_its_own():
    """A similar name is not evidence the right people were in the room -- it only shortlists."""
    result = attribute_deterministically(
        "Atlas Billing Migration kickoff", [{"name": "Someone Else", "email": "x@other.com"}],
        PROJECTS, {"p-atlas": [_stakeholder("Dana Reyes", "dana@acme.com")], "p-beacon": []},
    )

    assert result.project_id is None
    assert result.candidates[0]["id"] == "p-atlas"


def test_nothing_in_common_yields_no_shortlist_at_all():
    result = attribute_deterministically("Lunch", [], PROJECTS, {"p-atlas": [], "p-beacon": []})

    assert result.project_id is None and result.candidates == []


def test_a_bare_first_name_is_not_treated_as_a_match():
    stakeholders = {"p-atlas": [_stakeholder("Sam")]}

    assert score_projects_by_attendees([{"name": "Sam"}], stakeholders) == {}


def test_a_full_name_match_counts_without_an_email():
    stakeholders = {"p-atlas": [_stakeholder("Dana Reyes")]}

    assert score_projects_by_attendees([{"name": "dana  REYES"}], stakeholders) == {"p-atlas": 1}


def test_short_transcripts_are_a_single_chunk():
    assert chunk_transcript("a\nb\nc", max_chars=100) == ["a\nb\nc"]


def test_long_transcripts_split_on_line_boundaries_and_lose_nothing():
    lines = [f"Speaker {i}: {'word ' * 10}".strip() for i in range(40)]
    chunks = chunk_transcript("\n".join(lines), max_chars=200)

    assert len(chunks) > 1
    assert all(len(c) <= 200 for c in chunks)
    assert "\n".join(chunks).split("\n") == lines


def test_a_single_line_longer_than_the_limit_is_split_hard():
    chunks = chunk_transcript("x" * 250, max_chars=100)

    assert [len(c) for c in chunks] == [100, 100, 50]
