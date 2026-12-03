"""Live smoke test against the real Claude API. Excluded by default; run explicitly with
`pytest -m live`. Self-skips if no ANTHROPIC_API_KEY is set.

Structural only -- non-empty, structurally sensible answer, same limitation stated for every other
"no invented specifics"-style live check in this project.
"""

import pytest

from pmo_agents.config import settings
from pmo_agents.help_agent.agent import run_help_turn
from pmo_agents.llm_client import ClaudeClient

pytestmark = pytest.mark.live


def _require_api_key():
    if not settings.anthropic_api_key:
        pytest.skip("ANTHROPIC_API_KEY not set; skipping live model test")


def _user(conn):
    row = conn.execute(
        "INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id",
        ("help-live-test@example.com",),
    ).fetchone()
    return str(row["id"])


def test_live_help_bot_produces_sensible_non_empty_answer(pg_conn):
    _require_api_key()
    user_id = _user(pg_conn)

    result = run_help_turn(
        pg_conn, user_id, "How do I mark a milestone as completed?", llm_client=ClaudeClient(),
    )

    assert len(result["assistant_message"]) > 0
