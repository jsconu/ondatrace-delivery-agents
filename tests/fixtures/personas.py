"""FakeLLMClient + a scripted 10-turn conversation exercising the vague-answer, contradiction,
and finalization acceptance criteria — all deterministic, no live API call needed."""

from __future__ import annotations

from pmo_agents.llm_client import LLMTurnResult, ToolCall


class FakeLLMClient:
    """Implements the LLMClient protocol, replaying a pre-scripted sequence of LLMTurnResult
    objects — one per .send() call — in order."""

    def __init__(self, scripted_results: list[LLMTurnResult]):
        self._results = list(scripted_results)
        self.sent_messages_log: list[list[dict]] = []
        self.system_log: list[str] = []

    def send(self, system: str, messages: list[dict], tools: list[dict]) -> LLMTurnResult:
        self.sent_messages_log.append(messages)
        self.system_log.append(system)
        if not self._results:
            raise AssertionError("FakeLLMClient ran out of scripted results")
        return self._results.pop(0)


def text_result(text: str) -> LLMTurnResult:
    return LLMTurnResult(
        text=text,
        tool_calls=[],
        stop_reason="end_turn",
        raw_content=[{"type": "text", "text": text}],
    )


def tool_call_result(calls: list[tuple[str, str, dict]], text: str = "") -> LLMTurnResult:
    """calls: list of (tool_use_id, tool_name, tool_input)."""
    tool_calls = [ToolCall(id=cid, name=name, input=inp) for cid, name, inp in calls]
    raw_content = []
    if text:
        raw_content.append({"type": "text", "text": text})
    for c in tool_calls:
        raw_content.append({"type": "tool_use", "id": c.id, "name": c.name, "input": c.input})
    return LLMTurnResult(text=text, tool_calls=tool_calls, stop_reason="tool_use", raw_content=raw_content)


# A 10-stakeholder-turn conversation: vague answer at turn 4 (agent must ask a specific
# follow-up, not accept "make things better" or repeat the original question verbatim),
# a budget contradiction at turn 8 (agent must flag it before accepting the new figure),
# and finalization at turn 10 — well under the 20-turn bound.

STAKEHOLDER_MESSAGES = [
    "We should build a thing for the team.",
    "Let's call it Ops Dashboard. It's meant to replace manual status reporting.",
    "Jane Doe is sponsoring, budget is around $100k-150k.",
    "Make things better.",
    "We want status reports generated automatically instead of manually, and reduce reporting errors.",
    "Reports generated in under 5 minutes with zero manual entry.",
    "Dashboard covering all active projects.",
    "Actually, budget is closer to $500k.",
    "Sorry, $500k is right, scope expanded.",
    "That's everything, let's finalize.",
]

VAGUE_FOLLOWUP_TEXT = (
    "Could you be more specific — what would \"better\" look like, e.g. faster reporting or "
    "fewer errors?"
)

SCRIPTED_RESULTS = [
    # Turn 1: vague project idea -> clarifying follow-up, no save
    text_result(
        "That's pretty broad — could you tell me what specifically this project should "
        "accomplish, or give it a working name?"
    ),
    # Turn 2: name + problem statement confirmed, then asks for sponsor
    tool_call_result(
        [
            (
                "call_1",
                "save_charter_draft",
                {
                    "fields": {
                        "project_name": {"value": "Ops Dashboard", "confidence": "confirmed"},
                        "problem_statement": {
                            "value": "Replace manual status reporting",
                            "confidence": "confirmed",
                        },
                    }
                },
            )
        ]
    ),
    text_result("Great — who's sponsoring this project?"),
    # Turn 3: sponsor + budget confirmed, then asks for objectives
    tool_call_result(
        [
            (
                "call_2",
                "save_charter_draft",
                {
                    "fields": {
                        "sponsor": {"value": "Jane Doe", "confidence": "confirmed"},
                        "budget_estimate": {"value": "$100k-150k", "confidence": "confirmed"},
                    }
                },
            )
        ]
    ),
    text_result("Thanks. What are the concrete objectives for this project?"),
    # Turn 4: vague answer -> specific follow-up, NOT a repeat, NOT saved
    text_result(VAGUE_FOLLOWUP_TEXT),
    # Turn 5: objectives confirmed, then asks for success criteria
    tool_call_result(
        [
            (
                "call_3",
                "save_charter_draft",
                {
                    "fields": {
                        "objectives": {
                            "items": [
                                {"text": "Automate status report generation", "confidence": "confirmed"},
                                {"text": "Reduce reporting errors", "confidence": "confirmed"},
                            ]
                        }
                    }
                },
            )
        ]
    ),
    text_result("How will we know this project succeeded?"),
    # Turn 6: success criteria confirmed, then asks for scope
    tool_call_result(
        [
            (
                "call_4",
                "save_charter_draft",
                {
                    "fields": {
                        "success_criteria": {
                            "items": [
                                {
                                    "text": "Reports generated in under 5 minutes with zero manual entry",
                                    "confidence": "confirmed",
                                }
                            ]
                        }
                    }
                },
            )
        ]
    ),
    text_result("What's explicitly in scope?"),
    # Turn 7: scope_in confirmed, then asks if there's anything else
    tool_call_result(
        [
            (
                "call_5",
                "save_charter_draft",
                {
                    "fields": {
                        "scope_in": {
                            "items": [
                                {"text": "Dashboard covering all active projects", "confidence": "confirmed"}
                            ]
                        }
                    }
                },
            )
        ]
    ),
    text_result("Got it. Anything else before we lock this in?"),
    # Turn 8: budget contradiction -> flagged, surfaced to stakeholder before being accepted
    tool_call_result(
        [
            (
                "call_6",
                "flag_contradiction",
                {
                    "field": "budget_estimate",
                    "prior_value": "$100k-150k",
                    "new_value": "$500k",
                    "reasoning": "stated budget contradicts the earlier estimate",
                },
            )
        ]
    ),
    text_result(
        "Earlier you mentioned a budget of $100k-150k, but now $500k — which is correct, or "
        "has something changed?"
    ),
    # Turn 9: stakeholder confirms new figure -> saved
    tool_call_result(
        [
            (
                "call_7",
                "save_charter_draft",
                {"fields": {"budget_estimate": {"value": "$500k", "confidence": "confirmed"}}},
            )
        ]
    ),
    text_result("Understood, updating that. Anything else before I finalize?"),
    # Turn 10: finalize
    tool_call_result([("call_8", "finalize_charter", {})]),
    text_result("The charter is finalized. Thanks for walking through this!"),
]
