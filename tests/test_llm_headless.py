"""The headless Claude Code client (llm_headless.py): no API key reaches the child, and its JSON reply becomes a tool call."""
import json
from types import SimpleNamespace

import pytest

from pmo_agents import llm_headless as h

TOOL = {"name": "report", "description": "Report.", "input_schema": {"type": "object"}}


def _client(reply, seen, monkeypatch):
    monkeypatch.setattr(h.shutil, "which", lambda name: "claude")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-leak")

    def run(cmd, **kwargs):
        seen.update(cmd=cmd, **kwargs)
        return SimpleNamespace(stdout=json.dumps({"result": reply, "is_error": False}), stderr="", returncode=0)
    return h.HeadlessClaudeClient("sonnet", run=run)


def test_a_json_reply_becomes_a_tool_call_and_the_api_key_stays_out(monkeypatch):
    seen = {}
    client = _client('```json\n{"tool": "report", "input": {"insights": []}}\n```', seen, monkeypatch)

    result = client.send("system", [{"role": "user", "content": [{"type": "text", "text": "evidence here"}]}], [TOOL])

    assert [(c.name, c.input) for c in result.tool_calls] == [("report", {"insights": []})]
    assert result.stop_reason == "tool_use" and (result.input_tokens, result.output_tokens) == (0, 0)
    assert "ANTHROPIC_API_KEY" not in seen["env"]
    assert "evidence here" in seen["input"] and '"name": "report"' in seen["input"]
    assert seen["cmd"][seen["cmd"].index("--tools") + 1] == ""          # Claude Code's own tools are off


def test_a_reply_naming_no_known_tool_is_plain_text(monkeypatch):
    result = _client('{"tool": "delete_everything", "input": {}}', {}, monkeypatch).send("s", [{"role": "user", "content": "x"}], [TOOL])

    assert result.tool_calls == [] and result.stop_reason == "end_turn"


def test_claude_cli_models_are_refused_outside_local(monkeypatch):
    from pmo_agents import llm_router
    monkeypatch.setattr(llm_router.settings, "app_env", "production")
    with pytest.raises(RuntimeError, match="local runs only"):
        llm_router.client_for("claude-cli:sonnet")
