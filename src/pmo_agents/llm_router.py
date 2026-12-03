"""Which model does which work, from which provider -- the one place that decides.

Ondatrace's calls come in two tiers:
- light: high-volume, simple calls (sorting each new message: is this project work, and which?);
- main: everything that reads and judges (evidence into suggestions, portfolio reasoning, cycles,
  digests, conversations, industry watch).

Each tier is a model spec "provider:model", e.g. "anthropic:claude-sonnet-5" or "openai:gpt-6-luna",
set by AI_MAIN_MODEL / AI_LIGHT_MODEL (defaulting to ANTHROPIC_MODEL / ANTHROPIC_LIGHT_MODEL).
AI_STAGE_MODELS narrows this per pipeline stage (the cost-report labels in STAGES): e.g. Luna for
classification and Opus for portfolio_reasoning, everything else on its tier. for_stage() applies it.
"simulated:rules" routes a tier to a rule-based stand-in for testing at no cost (llm_simulated.py), and
while either tier is simulated the stage models are ignored, so they can't turn a free run into paid
calls. A call asks for a tier through for_model(client, light_model()); default_client() is a
RoutedClient, which sends each call to the right provider's client. Agents and tests keep using the one
LLMClient interface (send(system, messages, tools) -> LLMTurnResult, Anthropic-shaped messages and
tools); OpenAIClient translates to and from OpenAI's Responses API.

Costs: every call is recorded in standard-model-equivalent tokens (billing_equivalent), priced from
settings.llm_model_prices, so budgets and pilot cost reports stay right whatever the routing.
Industry watch's web search is an Anthropic server tool: routing the main tier to OpenAI makes it
fail with a clear configuration error rather than run without searching.
"""

from __future__ import annotations

import json
import threading

from pmo_agents.config import settings
from pmo_agents.server_ai import require_server_ai
from pmo_agents.llm_client import (
    LLM_TIMEOUT_SECONDS, ClaudeClient, LLMAuthenticationError, LLMConfigurationError, LLMTurnResult, ToolCall,
)

PROVIDERS = ("anthropic", "openai", "simulated", "claude-cli")


def spec(model: str | None) -> str:
    """'provider:model' for a model name; a bare name is Anthropic's (the original configuration)."""
    model = (model or "").strip()
    if not model:
        return f"anthropic:{settings.anthropic_model}"
    provider, sep, _ = model.partition(":")
    return model if sep and provider in PROVIDERS else f"anthropic:{model}"


def main_model() -> str:
    return spec(settings.ai_main_model or settings.anthropic_model)


def light_model() -> str:
    return spec(settings.ai_light_model or settings.anthropic_light_model)


def simulated() -> bool:
    """Whether either tier is the rule-based stand-in (llm_simulated.py) -- pages say so."""
    return main_model().startswith("simulated:") or light_model().startswith("simulated:")


# The pipeline stages a model can be chosen for (AI_STAGE_MODELS): the labels calls are metered under.
STAGES = ("classification", "project_evidence", "portfolio_reasoning", "portfolio_fast", "meeting_extract",
          "project_cycle", "portfolio_rollup", "portfolio_comms", "industry_watch", "digest")


def stage_model(stage: str) -> str | None:
    """The model AI_STAGE_MODELS routes `stage` to, or None to keep the tier's. None while AI is
    simulated: a stage setting must never turn a free local run into paid calls."""
    model = (settings.ai_stage_models or {}).get(stage)
    return spec(model) if model and not simulated() else None


def stage_models() -> dict[str, str]:
    """Every configured stage model in effect, by stage (for preflight and reports)."""
    return {s: m for s in sorted(settings.ai_stage_models or {}) if (m := stage_model(s))}


def prices(model: str | None) -> tuple[float, float, float, float]:
    """(input $/M, output $/M, cache-read multiplier, cache-write multiplier) for a model spec. An
    unpriced model is priced as the standard model, so its cost is never silently zero."""
    if spec(model).startswith(("simulated:", "claude-cli:")):
        return (0.0, 0.0, 0.0, 0.0)   # claude-cli runs on the Claude plan's allowance, not API credits
    row = settings.llm_model_prices.get(spec(model))
    if row is None:
        return (settings.llm_input_usd_per_million_tokens, settings.llm_output_usd_per_million_tokens, 0.1, 2.0)
    return tuple(float(x) for x in row)  # type: ignore[return-value]


def billing_equivalent(model: str | None, input_tokens: int, output_tokens: int,
                       cache_write: int = 0, cache_read: int = 0) -> tuple[int, int]:
    """(input, output) tokens at the standard model's prices (settings.llm_input/output_usd...) that
    cost what this call cost."""
    price_in, price_out, read_mult, write_mult = prices(model)
    billed_input = (input_tokens + cache_write * write_mult + cache_read * read_mult) * price_in
    return (round(billed_input / settings.llm_input_usd_per_million_tokens),
            round(output_tokens * price_out / settings.llm_output_usd_per_million_tokens))


def client_for(model: str, max_tokens: int = 2048, cache: bool = False):
    provider, _, name = spec(model).partition(":")
    if provider == "simulated":
        from pmo_agents.llm_simulated import SimulatedClient
        return SimulatedClient(name, max_tokens)
    if provider == "claude-cli":
        # Claude Code headless on the owner's Claude plan: local benchmark runs only, never a deployed app.
        if settings.app_env != "local":
            raise RuntimeError("claude-cli models are for local runs only (APP_ENV=local).")
        from pmo_agents.llm_headless import HeadlessClaudeClient
        return HeadlessClaudeClient(name, max_tokens)
    if provider == "openai":
        return OpenAIClient(name, max_tokens=max_tokens)
    return ClaudeClient(max_tokens=max_tokens, model=name, cache=cache)


class RoutedClient:
    """The default client: main-tier calls by default, and for_model(...) views for other tiers.
    Provider clients are created once per model and shared."""

    def __init__(self, max_tokens: int = 2048, cache: bool = False, model: str | None = None,
                 _clients: dict | None = None):
        self._max_tokens, self._cache = max_tokens, cache
        self._model = spec(model) if model else main_model()
        self._clients = _clients if _clients is not None else {"lock": threading.Lock()}

    def _client(self):
        key = (self._model, self._max_tokens, self._cache)
        with self._clients["lock"]:
            if key not in self._clients:
                self._clients[key] = client_for(self._model, self._max_tokens, self._cache)
            return self._clients[key]

    def with_model(self, model: str) -> "RoutedClient":
        return RoutedClient(self._max_tokens, self._cache, model, self._clients)

    def with_limits(self, max_tokens: int, cache: bool = False) -> "RoutedClient":
        return RoutedClient(max(max_tokens, self._max_tokens), cache or self._cache, self._model, self._clients)

    def send(self, system, messages, tools) -> LLMTurnResult:
        return self._client().send(system, messages, tools)


def default_client(max_tokens: int = 2048, cache: bool = False) -> RoutedClient:
    return RoutedClient(max_tokens=max_tokens, cache=cache)


# --- OpenAI ---------------------------------------------------------------------------------------

OPENAI_URL = "https://api.openai.com/v1/responses"
# An OpenAI output item kept verbatim in an assistant turn's content (reasoning items carry encrypted
# reasoning that must go back with the tool results). Only OpenAI reads them; Anthropic drops them.
OPENAI_ITEM = "openai_item"


def _text(content) -> str:
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text")


def to_openai_input(messages: list[dict]) -> list[dict]:
    """Anthropic-shaped messages (text blocks, tool_use in assistant turns, tool_result in user turns)
    -> Responses API input items. An assistant turn that came from OpenAI is replayed as its original
    output items, so reasoning stays paired with the calls it led to. Cache markers and other
    providers' blocks (Anthropic thinking) are dropped; OpenAI caches automatically."""
    items = []
    for m in messages:
        content = m.get("content")
        blocks = content if isinstance(content, list) else [{"type": "text", "text": content or ""}]
        blocks = [b for b in blocks if isinstance(b, dict)]
        if m["role"] == "assistant":
            original = [b["item"] for b in blocks if b.get("type") == OPENAI_ITEM]
            if original:
                items.extend(original)
                continue
            text = _text(blocks)
            if text:
                items.append({"role": "assistant", "content": text})
            items.extend({"type": "function_call", "call_id": b["id"], "name": b["name"],
                          "arguments": json.dumps(b.get("input") or {})} for b in blocks if b.get("type") == "tool_use")
            continue
        for b in blocks:
            if b.get("type") == "tool_result":
                result = b.get("content")
                items.append({"type": "function_call_output", "call_id": b["tool_use_id"],
                              "output": result if isinstance(result, str) else _text(result)})
        text = _text(blocks)
        if text:
            items.append({"role": "user", "content": text})
    return items


def to_openai_tools(tools: list[dict]) -> list[dict]:
    converted = []
    for t in tools or []:
        if "input_schema" not in t:
            raise LLMConfigurationError(
                f"The tool {t.get('name') or t.get('type')!r} is an Anthropic server tool (e.g. web search) and "
                "can't run on OpenAI. Route this work to an Anthropic model (AI_MAIN_MODEL or AI_STAGE_MODELS)."
            )
        # strict: false on purpose -- our schemas aren't written for strict mode (optional fields,
        # open objects), and Responses would otherwise try to coerce them.
        converted.append({"type": "function", "name": t["name"], "description": t.get("description", ""),
                          "parameters": t["input_schema"], "strict": False})
    return converted


def from_openai_response(model: str, body: dict) -> LLMTurnResult:
    text_parts, tool_calls, raw, refused = [], [], [], False
    for item in body.get("output") or []:
        raw.append({"type": OPENAI_ITEM, "item": item})
        if item.get("type") == "message":
            for part in item.get("content") or []:
                if part.get("type") == "output_text":
                    text_parts.append(part.get("text") or "")
                elif part.get("type") == "refusal":
                    refused = True
        elif item.get("type") == "function_call":
            try:
                args = json.loads(item.get("arguments") or "{}")
            except ValueError:
                args = {"_unparsed": item.get("arguments")}
            args = args if isinstance(args, dict) else {}
            tool_calls.append(ToolCall(id=item["call_id"], name=item.get("name", ""), input=args))
            raw.append({"type": "tool_use", "id": item["call_id"], "name": item.get("name", ""), "input": args})
    text = "".join(text_parts)
    if text:
        raw.append({"type": "text", "text": text})
    reason = (body.get("incomplete_details") or {}).get("reason") if body.get("status") == "incomplete" else None
    if tool_calls:
        stop = "tool_use"
    elif reason == "max_output_tokens":
        stop = "max_tokens"   # reasoning counts toward the limit, so this can come with no text at all
    elif reason == "content_filter" or refused:
        stop = "refusal"
    else:
        stop = "end_turn"
    usage = body.get("usage") or {}
    cached = (usage.get("input_tokens_details") or {}).get("cached_tokens") or 0
    # output_tokens includes reasoning tokens, which are billed as output.
    billed_in, billed_out = billing_equivalent(f"openai:{model}", (usage.get("input_tokens") or 0) - cached,
                                               usage.get("output_tokens") or 0, cache_read=cached)
    return LLMTurnResult(text=text, tool_calls=tool_calls, stop_reason=stop, raw_content=raw,
                         input_tokens=billed_in, output_tokens=billed_out, cache_read_tokens=cached,
                         model=f"openai:{model}")


class OpenAIClient:
    """The LLMClient interface over OpenAI's Responses API (plain HTTPS; no SDK needed). Requests are
    not stored at OpenAI (store: false); reasoning comes back encrypted and is sent back with the
    tool results, which is what Responses needs for function calling with reasoning on."""

    def __init__(self, model: str, max_tokens: int = 2048, post=None):
        self._model, self._max_tokens = model, max_tokens
        self._post = post  # tests pass a fake; the real one is httpx.post

    def with_model(self, model: str):
        return client_for(model, self._max_tokens)

    def with_limits(self, max_tokens: int, cache: bool = False) -> "OpenAIClient":
        return OpenAIClient(self._model, max(max_tokens, self._max_tokens), self._post)

    def send(self, system, messages, tools) -> LLMTurnResult:
        require_server_ai()
        if not settings.openai_api_key and self._post is None:
            raise LLMConfigurationError("OpenAI credentials are missing. Configure OPENAI_API_KEY, then restart.")
        request = {"model": self._model, "max_output_tokens": self._max_tokens, "store": False,
                   "instructions": system if isinstance(system, str) else _text(system),
                   "input": to_openai_input(messages)}
        if settings.openai_reasoning_effort:
            request["reasoning"] = {"effort": settings.openai_reasoning_effort}
        if tools:
            request["tools"] = to_openai_tools(tools)
        post = self._post
        if post is None:
            import httpx
            post = httpx.post
        response = post(OPENAI_URL, json=request, timeout=LLM_TIMEOUT_SECONDS,
                        headers={"Authorization": f"Bearer {settings.openai_api_key}"})
        if response.status_code == 401:
            raise LLMAuthenticationError("AI authentication failed (HTTP 401). Verify OPENAI_API_KEY in the running service.")
        if response.status_code >= 400:
            # No response body: it can echo the request, which carries source text.
            raise RuntimeError(f"OpenAI request failed (HTTP {response.status_code}).")
        return from_openai_response(self._model, response.json())
