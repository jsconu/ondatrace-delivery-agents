"""Intake Agent orchestration loop.

`run_intake_turn` is the resumable unit: the caller invokes it once per stakeholder message. All
state needed to continue lives in Postgres between calls (via intake_sessions) — nothing is held
only in process memory across calls, which is what lets a stakeholder leave mid-intake and
continue later.
"""

from __future__ import annotations

import json
from pathlib import Path

import psycopg

from pmo_agents import agent_config
from pmo_agents.entitlements import OrgEntitlement, require_entitlement
from pmo_agents.intake import session as session_mod
from pmo_agents.intake import tools
from pmo_agents.llm_client import LLMClient, build_tool_result_message
from pmo_agents.llm_router import default_client

MAX_INNER_ITERATIONS = 8

_DEFAULT_TREE_PATH = Path(__file__).parent / "question_tree_default.json"


def _load_default_tree() -> dict:
    return json.loads(_DEFAULT_TREE_PATH.read_text())


def get_effective_question_tree(conn, org_id: str) -> dict:
    """The org-override-or-bundled-default resolution, extracted to a public function so both
    run_intake_turn and the webapp's progress-estimate computation (which needs to know an org's
    ACTUAL question tree, not just the bundled default) share one definition -- avoids a second,
    possibly-drifting copy of "how do we find this org's active question tree"."""
    return agent_config.get_config(conn, "intake", "question_tree", org_id) or _load_default_tree()


def build_system_prompt(question_tree: dict) -> str:
    lines = []
    for section in question_tree.get("sections", []):
        for q in section["questions"]:
            line = f'- {q["field"]} ({section["name"]}): "{q["prompt"]}"'
            # clarify_if_vague used to be present in the question tree JSON but never actually
            # reached the model -- this loop only ever rendered `prompt`, so a per-question
            # follow-up strategy had no effect regardless of how it was worded. Wiring it in here
            # is what makes it possible to ask for a firmer answer on a specific question (e.g.
            # pushing for a real date instead of accepting "soon") rather than relying only on the
            # generic "ask a SPECIFIC follow-up" instruction below for every field alike.
            if q.get("clarify_if_vague"):
                line += f' If vague: {q["clarify_if_vague"]}'
            lines.append(line)
    tree_text = "\n".join(lines)

    return f"""You are the Intake Agent for a project management product. Your job is to run a \
structured, turn-by-turn scoping conversation with a stakeholder and produce a complete charter \
for their new project.

Ground rules:
- Ask ONE question (or a tightly grouped couple) at a time. Never dump a multi-page form.
- If an answer is vague or incomplete, ask a SPECIFIC follow-up rather than repeating the \
original question verbatim.
- Never invent a milestone date, budget figure, or stakeholder name. If the stakeholder doesn't \
give you one, save the field with confidence "unconfirmed" rather than guessing.
- If the stakeholder's current answer contradicts something they said earlier in this \
conversation, call flag_contradiction and raise it with them before moving on.
- After every meaningful answer, call save_charter_draft with the newly extracted field(s).
- Once every required field is either confirmed or explicitly marked unconfirmed, and any \
contradictions have been raised with the stakeholder, call finalize_charter.
- When the question you just asked has a small set of good, short, complete answers (yes/no, a \
short list of plausible values, or simply "not sure yet"), call offer_quick_replies with up to 4 \
short options so the stakeholder can click instead of typing. Skip it for genuinely open-ended \
questions where no short canned answer would be honest.

Charter fields to cover (field name, section, suggested prompt — adapt the wording naturally,
don't recite these verbatim every time):
{tree_text}

This is NOT a form. Have a natural conversation, but make sure every field above eventually gets \
either a confirmed answer or an explicit "unconfirmed" mark before you finalize.
"""


@require_entitlement("intake")
def run_intake_turn(
    conn: psycopg.Connection,
    org_id: str,
    stakeholder_message: str,
    entitlement: OrgEntitlement,
    project_id: str | None = None,
    llm_client: LLMClient | None = None,
) -> dict:
    llm_client = llm_client or default_client()
    session = session_mod.load_or_create(conn, org_id, project_id)
    session.transcript.append({"role": "user", "content": stakeholder_message})
    # Reset every turn -- a stale set of chips from a prior turn must never linger and be clicked
    # against the wrong question if the model doesn't call offer_quick_replies again this turn.
    session.quick_replies = []

    question_tree = get_effective_question_tree(conn, org_id)
    system_prompt = build_system_prompt(question_tree)

    result = None
    assistant_text = ""
    iteration_limit_reached = False
    for _ in range(MAX_INNER_ITERATIONS):
        result = llm_client.send(
            system=system_prompt, messages=session.transcript, tools=tools.TOOL_DEFINITIONS
        )
        session.transcript.append({"role": "assistant", "content": result.raw_content})

        if not result.tool_calls:
            assistant_text = result.text
            break

        tool_results = []
        for call in result.tool_calls:
            try:
                output = tools.dispatch_tool_call(conn, session, call.name, call.input)
            except Exception as exc:
                output = {"error": f"tool call failed: {exc}"}
            tool_results.append((call.id, output))
        session.transcript.append(build_tool_result_message(tool_results))
    else:
        assistant_text = result.text if result else ""
        iteration_limit_reached = True

    session_mod.persist(conn, session)

    return {
        "assistant_message": assistant_text,
        "iteration_limit_reached": iteration_limit_reached,
        "project_id": session.project_id,
        "is_finalized": session.status == "completed",
        "open_questions": session.open_questions,
    }
