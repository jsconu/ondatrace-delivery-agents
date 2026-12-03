"""A model client that asks Claude Code in headless mode (`claude -p`) instead of the Anthropic API.

For local benchmark runs only: the call is made by the Claude Code installed on this machine, signed in to the
owner's Claude plan, so it counts against the plan's allowance and spends no API credits. Chosen with a model spec
of `claude-cli:<model>` (AI_MAIN_MODEL=claude-cli:sonnet); llm_router.client_for refuses it outside APP_ENV=local.

The API key is removed from the child's environment, because Claude Code bills the API when it finds one. Claude
Code's own tools, settings, memory files and MCP servers are switched off: the model only sees the system prompt
and the request, and answers with one JSON object naming the tool call, which is turned back into a ToolCall.
"""
import json
import os
import shutil
import subprocess
import tempfile
import uuid

from pmo_agents.llm_client import LLMTurnResult, ToolCall

TIMEOUT_SECONDS = 600
REPLY_FORMAT = """

How to answer: you cannot call tools directly here. Reply with exactly one JSON object and nothing else (no prose, \
no code fence):
  {"tool": "<tool name>", "input": { ...arguments matching that tool's input_schema... }}
or, only when no tool applies:
  {"text": "<your answer>"}
The tools available to you are listed in the request under "tools"."""


class HeadlessError(RuntimeError):
    """Claude Code could not be run or gave no usable answer."""


def _blocks(content) -> list[dict]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [b for b in content or [] if isinstance(b, dict)]


def render(messages: list[dict], tools: list[dict]) -> str:
    """The request as one text: the tool definitions, then the conversation so far."""
    parts = ["tools:\n" + json.dumps([{k: t[k] for k in ("name", "description", "input_schema") if k in t}
                                      for t in tools], ensure_ascii=False)]
    for m in messages:
        for b in _blocks(m.get("content")):
            kind = b.get("type")
            if kind == "text":
                parts.append(f"[{m.get('role')}]\n{b.get('text', '')}")
            elif kind == "tool_use":
                parts.append("[assistant called a tool]\n" + json.dumps(
                    {"tool": b.get("name"), "input": b.get("input")}, ensure_ascii=False, default=str))
            elif kind == "tool_result":
                result = b.get("content")
                parts.append("[tool result]\n" + (result if isinstance(result, str)
                                                  else json.dumps(result, ensure_ascii=False, default=str)))
    return "\n\n".join(parts)


def parse(reply: str) -> dict | None:
    """The JSON object in the model's reply, tolerating a code fence or a stray sentence around it."""
    start, end = reply.find("{"), reply.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(reply[start:end + 1])
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


class HeadlessClaudeClient:
    def __init__(self, model: str = "sonnet", max_tokens: int = 2048, run=subprocess.run):
        self.model, self.max_tokens, self._run = model or "sonnet", max_tokens, run

    def with_limits(self, max_tokens: int, cache: bool = False):
        return HeadlessClaudeClient(self.model, max_tokens, self._run)

    def send(self, system: str, messages: list[dict], tools: list[dict]) -> LLMTurnResult:
        binary = shutil.which("claude")
        if not binary:
            raise HeadlessError("Claude Code (the `claude` command) is not installed on this machine.")
        env = {k: v for k, v in os.environ.items()
               if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN") and not k.startswith("CLAUDE")}
        with tempfile.TemporaryDirectory() as empty:
            prompt_file = os.path.join(empty, "system.txt")
            with open(prompt_file, "w", encoding="utf-8") as f:
                f.write(system + REPLY_FORMAT)
            done = self._run(
                [binary, "-p", "--model", self.model, "--system-prompt-file", prompt_file, "--tools", "",
                 "--strict-mcp-config", "--setting-sources", "", "--output-format", "json"],
                input=render(messages, tools), capture_output=True, text=True, encoding="utf-8", env=env, cwd=empty,
                timeout=TIMEOUT_SECONDS)
        try:
            outer = json.loads(done.stdout)
        except ValueError:
            raise HeadlessError(f"Claude Code gave no JSON result (exit {done.returncode}): {(done.stderr or done.stdout)[:300]}")
        if outer.get("is_error") or not isinstance(outer.get("result"), str):
            raise HeadlessError(f"Claude Code reported an error: {str(outer.get('result'))[:300]}")
        tokens = {}   # billed tokens stay 0: the call is covered by the Claude plan, not charged per token
        answer = parse(outer["result"])
        names = {t["name"] for t in tools}
        if answer and answer.get("tool") in names and isinstance(answer.get("input"), dict):
            call = ToolCall(id=f"cli_{uuid.uuid4().hex[:12]}", name=answer["tool"], input=answer["input"])
            return LLMTurnResult(text="", tool_calls=[call], stop_reason="tool_use", raw_content=[
                {"type": "tool_use", "id": call.id, "name": call.name, "input": call.input}], **tokens)
        text = answer["text"] if answer and isinstance(answer.get("text"), str) else outer["result"]
        return LLMTurnResult(text=text, tool_calls=[], stop_reason="end_turn",
                             raw_content=[{"type": "text", "text": text}], **tokens)
