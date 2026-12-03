"""Work Signal Agent against the real model on a labeled corpus (tests/fixtures/work_signal_corpus.py).
Excluded by default (see pyproject addopts); run explicitly with `pytest -m live`. Self-skips if no
ANTHROPIC_API_KEY is set.

Guards the regression that shipped once: the tool description still said "only a NEW project, not an
update on existing work" after the prompt had moved to source-first discovery, so status updates,
blockers and date risks about work nobody had modeled were dropped (9/22 of these messages flagged).
Most real work reaches Ondatrace exactly that way, so recall here is the metric that matters.
"""

import pytest

from pmo_agents.agent_contract import apply_agent_contract
from pmo_agents.config import settings
from pmo_agents.llm_client import ClaudeClient
from pmo_agents.project_signal_agent import agent, tools
from tests.fixtures.work_signal_corpus import CORPUS

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not settings.anthropic_api_key, reason="needs a real ANTHROPIC_API_KEY"),
]


def _flagged(client, message) -> list[str]:
    result = client.send(
        system=apply_agent_contract(agent.SYSTEM_PROMPT),
        messages=[{"role": "user", "content": (
            f"Source: {message['source']}\nAuthor: {message['author']}\nMessage:\n{message['body']}"
        )}],
        tools=tools.TOOL_DEFINITIONS,
    )
    return [c.input["suggested_name"] for c in result.tool_calls if c.name == "flag_project_signal"]


def test_status_updates_and_blockers_about_unmodeled_work_are_flagged_and_noise_is_not():
    client = ClaudeClient()
    decisions = [(m, _flagged(client, m)) for m in CORPUS]

    real = [(m, f) for m, f in decisions if m["work"]]
    missed = [m["body"][:60] for m, f in real if not f]
    noise_flagged = [m["body"][:60] for m, f in decisions if not m["work"] and f]

    # Measured at 22/22 over two runs when this prompt was written; allow one miss for model variance.
    assert len(missed) <= 1, missed
    assert noise_flagged == []
