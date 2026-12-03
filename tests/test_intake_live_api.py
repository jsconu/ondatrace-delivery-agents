"""Live smoke tests against the real Claude API. Excluded by default (see pyproject.toml
addopts); run explicitly with `pytest -m live`. Self-skips if no ANTHROPIC_API_KEY is set.

This is the only place actual model behavior (not scripted FakeLLMClient behavior) is under
test — treat it as an ongoing regression/eval check over time, not a one-off gate, since the
contradiction-detection split (deterministic value-diffing vs. the model's own semantic judgment
on free text) means there's no server-side guarantee the model always catches a contradiction,
only prompt engineering.
"""

import pytest

from pmo_agents.config import settings
from pmo_agents.intake.agent import run_intake_turn
from pmo_agents.llm_client import ClaudeClient

pytestmark = pytest.mark.live


def _require_api_key():
    # Check the loaded settings, not os.environ directly — the key may only live in .env
    # (loaded by pydantic-settings), never exported as a real OS environment variable.
    if not settings.anthropic_api_key:
        pytest.skip("ANTHROPIC_API_KEY not set; skipping live model test")


def test_live_intake_asks_clarifying_follow_up_on_vague_answer(pg_conn, entitled_org_id):
    _require_api_key()
    client = ClaudeClient()

    result = run_intake_turn(pg_conn, entitled_org_id, "We need a thing.", llm_client=client)

    assert result["assistant_message"]
    assert not result["is_finalized"]


def test_live_intake_full_conversation_completes_and_flags_contradiction(pg_conn, entitled_org_id):
    _require_api_key()
    client = ClaudeClient()

    messages = [
        "We're building an internal tool called Ops Dashboard, sponsored by Jane Doe, to replace "
        "manual weekly status reporting.",
        "Budget is around $100k to $150k.",
        "Actually, thinking about it more, the budget is really more like $500k.",
        "Sorry, you're right to check — $500k is correct, the scope grew.",
        "Objectives: automate report generation and cut reporting errors. Success looks like "
        "reports generating in under 5 minutes with no manual entry. In scope: a dashboard "
        "covering all active projects. That's everything — please finalize.",
    ]

    project_id = None
    turns = 0
    for message in messages:
        result = run_intake_turn(
            pg_conn, entitled_org_id, message, project_id=project_id, llm_client=client
        )
        project_id = result["project_id"]
        turns += 1
        if result["is_finalized"]:
            break

    assert turns < 20

    session_row = pg_conn.execute(
        "SELECT contradictions FROM intake_sessions WHERE project_id = %s", (project_id,)
    ).fetchone()
    assert len(session_row["contradictions"]) >= 1
