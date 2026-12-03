"""The one loop every tool-calling agent runs: send, run the tools the model asked for, send the
results back, until the agent is done.

It owns the parts that are easy to get subtly wrong, so each agent doesn't carry its own copy:
- a reply cut off at the output-token limit keeps whatever completed (text, server-side search
  results, whole tool calls), runs those calls -- a half-written last call fails its agent's own
  validation and goes back as an error -- and asks the model to carry on, briefly;
- a paused server-side tool turn (web search, `pause_turn`) is sent back as-is so it can resume;
- a tool that raises is reported to the model as an error instead of ending the run;
- the run stops when the agent says it's done, the model stops calling tools, or after
  `max_iterations` model calls.

Agents supply only their tool definitions and `dispatch(name, input) -> result dict`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from pmo_agents.llm_client import LLMClient, LLMTurnResult, build_tool_result_message

DEFAULT_CONTINUE = "Your last reply was cut off. Continue, making at most two short tool calls per reply."


@dataclass
class LoopOutcome:
    calls: int            # model calls made
    stopped: str          # "done" | "no_tool_calls" | "max_iterations"


def add_user_text(messages: list[dict], text: str) -> None:
    """Append a user instruction, merging into the last message when it is already the user's turn
    (the API wants user and assistant turns to alternate). Never adds the same text twice in a row."""
    last = messages[-1]
    if last["role"] != "user":
        messages.append({"role": "user", "content": text})
        return
    content = last["content"]
    blocks = [{"type": "text", "text": content}] if isinstance(content, str) else list(content)
    if not (blocks and blocks[-1].get("type") == "text" and blocks[-1].get("text") == text):
        blocks.append({"type": "text", "text": text})
    last["content"] = blocks


def run_tool_loop(
    llm_client: LLMClient,
    *,
    system: str,
    messages: list[dict],
    tools: list[dict],
    dispatch: Callable[[str, dict], dict],
    is_done: Callable[[], bool] = lambda: False,
    observe: Callable[[LLMTurnResult], None] | None = None,
    max_iterations: int = 8,
    continue_prompt: str = DEFAULT_CONTINUE,
) -> LoopOutcome:
    """Run the conversation in `messages` (mutated in place) to completion. Raises whatever the LLM
    client raises; callers that write state run this inside a savepoint."""
    for call_number in range(1, max_iterations + 1):
        turn = llm_client.send(system=system, messages=messages, tools=tools)
        if observe:
            observe(turn)
        cut_off = turn.stop_reason == "max_tokens"
        if turn.raw_content:
            messages.append({"role": "assistant", "content": turn.raw_content})
        if turn.stop_reason == "pause_turn":
            continue
        if not turn.tool_calls:
            if cut_off:
                add_user_text(messages, continue_prompt)
                continue
            return LoopOutcome(call_number, "no_tool_calls")
        outputs = []
        for call in turn.tool_calls:
            try:
                output = dispatch(call.name, call.input or {})
            except Exception as exc:  # noqa: BLE001 -- a failing tool goes back to the model, not up
                output = {"error": f"tool call failed: {exc}"}
            outputs.append((call.id, output))
        messages.append(build_tool_result_message(outputs))
        if cut_off:
            add_user_text(messages, continue_prompt)
        if is_done():
            return LoopOutcome(call_number, "done")
    return LoopOutcome(max_iterations, "max_iterations")
