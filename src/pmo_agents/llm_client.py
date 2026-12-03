"""The only module that imports `anthropic`. Everything downstream (agent.py, tools.py in any
agent package) depends only on the LLMClient protocol and the LLMTurnResult/ToolCall shapes, so
tests can swap in a FakeLLMClient without touching the real SDK.
"""

from __future__ import annotations

import json
import re
import threading
from time import perf_counter
from dataclasses import dataclass, field
from typing import Protocol

from pmo_agents.config import settings
from pmo_agents.server_ai import require_server_ai


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict


@dataclass
class LLMTurnResult:
    text: str
    tool_calls: list[ToolCall]
    stop_reason: str
    raw_content: list[dict]
    # What the call was billed for, in standard-model tokens: a call to the light model, or input
    # written to or read from the prompt cache, is converted at its price relative to the standard
    # model (billing_equivalent), so every usage total and cost estimate stays right without
    # knowing which model or cache was used. Defaults to 0 so the test fakes need no change.
    input_tokens: int = 0
    output_tokens: int = 0
    # The raw cache counts behind input_tokens, for reporting how much caching saved.
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    # Server-side web searches the call ran, billed per search on top of tokens.
    web_searches: int = 0
    # Pages returned by the server-side web search tool in this turn ({url, title, page_age}), so a
    # caller can check that anything the model cites was really found. Empty unless web search ran.
    search_results: list[dict] = field(default_factory=list)
    # The "provider:model" spec that answered, so usage can be broken down by model. Empty from fakes.
    model: str = ""


class LLMClient(Protocol):
    def send(self, system: str, messages: list[dict], tools: list[dict]) -> LLMTurnResult: ...


def build_tool_result_message(results: list[tuple[str, dict]]) -> dict:
    """Builds the single user-role message carrying tool results for one or more tool calls,
    per the Anthropic Messages API's tool_result content-block shape.

    `default=str` handles values a DB-facing tool naturally returns that json can't serialize
    directly (UUID, date/datetime, Decimal, etc.) — every agent's tool dispatch returns raw
    psycopg row values, so this is a boundary concern, not something each agent should have to
    remember to stringify itself.
    """
    return {
        "role": "user",
        "content": [
            {
                "type": "tool_result",
                "tool_use_id": tool_use_id,
                "content": json.dumps(result, default=str),
            }
            for tool_use_id, result in results
        ],
    }


# Long enough for a turn that runs several web searches server-side.
LLM_TIMEOUT_SECONDS = 240


class LLMConfigurationError(RuntimeError):
    """A missing local credential, with no secret values in the error."""


class LLMAuthenticationError(RuntimeError):
    """The provider rejected authentication; safe for logs and job results."""


def billing_equivalent(model: str | None, input_tokens: int, output_tokens: int,
                       cache_write: int = 0, cache_read: int = 0) -> tuple[int, int]:
    """(input, output) tokens at the standard model's prices that cost what this call cost
    (pmo_agents/llm_router.py prices each model)."""
    from pmo_agents.llm_router import billing_equivalent as priced
    return priced(model, input_tokens, output_tokens, cache_write, cache_read)


def for_limits(client, max_tokens: int, cache: bool = False):
    """The same client allowing answers up to `max_tokens` (and prompt caching, if asked), where the
    client supports it; test fakes are returned unchanged. For callers that are handed a client --
    the worker's usage meter, a comparison adapter -- but need longer answers than its default."""
    limit = getattr(client, "with_limits", None)
    return limit(max_tokens, cache) if callable(limit) else client


def for_model(client, model: str):
    """The same client asking for `model` on its calls, where the client supports choosing (the real
    client and the usage meters do); test fakes are returned unchanged."""
    choose = getattr(client, "with_model", None)
    return choose(model) if callable(choose) else client


def for_stage(client, stage: str):
    """Attribute calls to a fixed pipeline stage when the client supports metering, and send them to
    the stage's model when AI_STAGE_MODELS names one (llm_router.stage_model).

    Stage names are code constants, never source text, org/user ids or project names. Test fakes pass
    through unchanged.
    """
    label = getattr(client, "with_stage", None)
    return label(stage) if callable(label) else to_stage_model(client, stage)


def to_stage_model(client, stage: str):
    """`client` sending to the model AI_STAGE_MODELS names for `stage`, or unchanged. The one place
    stage-to-model routing happens, for metered (CountingLLMClient.with_stage) and other clients."""
    from pmo_agents.llm_router import stage_model
    model = stage_model(stage)
    return for_model(client, model) if model else client


class ClaudeClient:
    _max_tokens = 2048  # longest answer allowed per call
    _model = None       # None: settings.anthropic_model
    _cache = False

    def __init__(self, max_tokens: int = 2048, model: str | None = None, cache: bool = False):
        # Routes create clients before validating input and permissions. Credential checks belong
        # at the first actual call, so a no-call validation path can still work without a key.
        # cache: mark the system prompt and tools for prompt caching (callers may also mark their
        # own message blocks with cache_control).
        self._max_tokens = max_tokens
        self._model = model
        self._cache = cache
        self._client = None
        self._client_lock = threading.Lock()

    def with_model(self, model: str):
        """This client for `model` -- a "provider:model" spec or a bare Anthropic model name; another
        provider's model gets that provider's client (pmo_agents/llm_router.py)."""
        from pmo_agents.llm_router import client_for, spec
        if not spec(model).startswith("anthropic:"):
            return client_for(model, self._max_tokens, self._cache)
        twin = ClaudeClient(self._max_tokens, spec(model).partition(":")[2], self._cache)
        twin._client, twin._client_lock = self._client, self._client_lock
        return twin

    def with_limits(self, max_tokens: int, cache: bool = False) -> "ClaudeClient":
        twin = ClaudeClient(max(max_tokens, self._max_tokens), self._model, cache or self._cache)
        twin._client, twin._client_lock = self._client, self._client_lock
        return twin

    def send(self, system: str, messages: list[dict], tools: list[dict]) -> LLMTurnResult:
        require_server_ai()
        import anthropic

        if self._client is None:
            with self._client_lock:
                if self._client is None:
                    if not settings.anthropic_api_key:
                        raise LLMConfigurationError(
                            "AI credentials are missing. Configure ANTHROPIC_API_KEY in this process's "
                            "environment or the repository-root .env file, then restart the process."
                        )
                    # Share one SDK client across concurrent classifications and bound attempts.
                    self._client = anthropic.Anthropic(
                        api_key=settings.anthropic_api_key, timeout=LLM_TIMEOUT_SECONDS, max_retries=2,
                    )

        model = self._model or settings.anthropic_model
        # A stored conversation that an OpenAI model answered earlier carries its raw output items;
        # they mean nothing here and the API would reject them.
        from pmo_agents.llm_router import OPENAI_ITEM
        messages = [{**m, "content": [b for b in m["content"] if not (isinstance(b, dict) and b.get("type") == OPENAI_ITEM)]}
                    if isinstance(m.get("content"), list) else m for m in messages]
        cache_control = {"type": "ephemeral", "ttl": settings.llm_cache_ttl}
        request = dict(model=model, max_tokens=self._max_tokens, system=system, messages=messages, tools=tools)
        if self._cache:
            request["system"] = [{"type": "text", "text": system, "cache_control": cache_control}]
            request["tools"] = tools[:-1] + [{**tools[-1], "cache_control": cache_control}] if tools else tools
        try:
            try:
                response = self._client.messages.create(**request)
            except anthropic.BadRequestError:
                if not _uses_cache(request):
                    raise
                # Caching is an optimization: if the API refuses its options, send the same request
                # without them rather than fail the work.
                require_server_ai()
                response = self._client.messages.create(**_without_cache(request, system, tools))
        except anthropic.AuthenticationError:
            # Provider exceptions can carry request/response details. Keep the actionable reason,
            # without copying those details into worker logs, persisted errors or adapter stderr.
            raise LLMAuthenticationError(
                "AI authentication failed (HTTP 401). Verify or replace ANTHROPIC_API_KEY "
                "in the running service, then deploy the variable change."
            ) from None

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        raw_content: list[dict] = []
        search_results: list[dict] = []

        for block in response.content:
            if block.type == "text":
                text_parts.append(block.text)
                raw_content.append({"type": "text", "text": block.text})
            elif block.type == "tool_use":
                tool_calls.append(ToolCall(id=block.id, name=block.name, input=block.input))
                raw_content.append(
                    {"type": "tool_use", "id": block.id, "name": block.name, "input": block.input}
                )
            elif block.type in ("server_tool_use", "web_search_tool_result"):
                # Server-side tools (web search) run inside the API call. Their blocks must be sent
                # back verbatim on the next turn, encrypted content included.
                raw_content.append(block.model_dump(mode="json", exclude_none=True))
                if block.type == "web_search_tool_result" and isinstance(block.content, list):
                    search_results.extend(
                        {"url": r.url, "title": r.title, "page_age": getattr(r, "page_age", None)}
                        for r in block.content if getattr(r, "type", None) == "web_search_result"
                    )

        usage = getattr(response, "usage", None)
        cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
        cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
        billed_input, billed_output = billing_equivalent(
            model, getattr(usage, "input_tokens", 0) or 0, getattr(usage, "output_tokens", 0) or 0, cache_write, cache_read,
        )
        return LLMTurnResult(
            text="".join(text_parts),
            tool_calls=tool_calls,
            stop_reason=response.stop_reason,
            raw_content=raw_content,
            input_tokens=billed_input,
            output_tokens=billed_output,
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
            web_searches=getattr(getattr(usage, "server_tool_use", None), "web_search_requests", 0) or 0,
            search_results=search_results,
            model=f"anthropic:{model}",
        )


def _uses_cache(request: dict) -> bool:
    return "cache_control" in json.dumps(request, default=str)


def _strip_cache(value):
    if isinstance(value, dict):
        return {k: _strip_cache(v) for k, v in value.items() if k != "cache_control"}
    if isinstance(value, list):
        return [_strip_cache(v) for v in value]
    return value


def _without_cache(request: dict, system: str, tools: list[dict]) -> dict:
    return {**request, "system": system, "tools": tools, "messages": _strip_cache(request["messages"])}


class CountingLLMClient:
    """Wraps any LLMClient and counts what passes through it, so unattended runs can record what
    they spent and be held to a cap. Every attempted call is counted (a call that then fails may
    still have cost something, and a cap should err toward stopping early); tokens are only known
    for calls that returned."""

    def __init__(self, inner: LLMClient, _shared: dict | None = None, *, _stage: str = "unattributed"):
        self._inner = inner
        self._stage = _stage
        # Counts live in one shared dict so a view for another model (with_model) adds to the same
        # totals; the lock covers several threads calling through it at once.
        self._shared = _shared or {"lock": threading.Lock(), "calls": 0, "input_tokens": 0, "output_tokens": 0,
                                   "web_searches": 0, "cache_read_tokens": 0, "cache_write_tokens": 0,
                                   "stages": {}, "labelled": False}

    def with_model(self, model: str) -> "CountingLLMClient":
        return CountingLLMClient(for_model(self._inner, model), self._shared, _stage=self._stage)

    def with_limits(self, max_tokens: int, cache: bool = False) -> "CountingLLMClient":
        return CountingLLMClient(for_limits(self._inner, max_tokens, cache), self._shared, _stage=self._stage)

    def with_call_limit(self, limit: int) -> "CountingLLMClient":
        if not isinstance(limit, int) or limit < 0:
            raise ValueError('Call limit must be a nonnegative integer.')
        with self._shared['lock']:
            existing = self._shared.get('call_limit')
            self._shared['call_limit'] = min(existing, limit) if existing is not None else limit
        return self

    def with_stage(self, stage: str) -> "CountingLLMClient":
        """An independent labelled view sharing the same totals and lock, safe across threads. Its
        calls go to the stage's model when AI_STAGE_MODELS names one."""
        if not isinstance(stage, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", stage):
            raise ValueError("Use a fixed lowercase pipeline stage name, at most 64 characters.")
        with self._shared["lock"]:
            self._shared["labelled"] = True
        return CountingLLMClient(to_stage_model(self._inner, stage), self._shared, _stage=stage)

    def send(self, system: str, messages: list[dict], tools: list[dict]) -> LLMTurnResult:
        with self._shared["lock"]:
            if self._shared.get('call_limit') is not None and self._shared['calls'] >= self._shared['call_limit']:
                from pmo_agents.llm_usage import AIUsageLimitError
                raise AIUsageLimitError("The org's daily AI allowance is spent; remaining passes wait for the next run.")
            self._shared["calls"] += 1
            stage = self._shared["stages"].setdefault(self._stage, {
                "calls": 0, "failed_calls": 0, "input_tokens": 0, "output_tokens": 0,
                "web_searches": 0, "cache_read_tokens": 0, "cache_write_tokens": 0,
                "elapsed_ms": 0.0,
            })
            stage["calls"] += 1
        started = perf_counter()
        try:
            result = self._inner.send(system, messages, tools)
        except Exception:
            with self._shared["lock"]:
                stage["failed_calls"] += 1
            raise
        finally:
            with self._shared["lock"]:
                stage["elapsed_ms"] += (perf_counter() - started) * 1000
        with self._shared["lock"]:
            model = getattr(result, "model", "") or ""
            by_model = self._shared.setdefault("models", {}).setdefault(model, {
                "calls": 0, "input_tokens": 0, "output_tokens": 0}) if model else None
            for key in ("input_tokens", "output_tokens", "web_searches", "cache_read_tokens", "cache_write_tokens"):
                value = getattr(result, key, 0) or 0
                self._shared[key] += value
                stage[key] += value
            if by_model is not None:
                by_model["calls"] += 1
                by_model["input_tokens"] += getattr(result, "input_tokens", 0) or 0
                by_model["output_tokens"] += getattr(result, "output_tokens", 0) or 0
        return result

    calls = property(lambda self: self._shared["calls"])
    input_tokens = property(lambda self: self._shared["input_tokens"])
    output_tokens = property(lambda self: self._shared["output_tokens"])
    web_searches = property(lambda self: self._shared["web_searches"])

    @property
    def usage(self) -> dict:
        with self._shared["lock"]:
            usage = {key: self._shared[key] for key in ("calls", "input_tokens", "output_tokens", "web_searches")}
            if self._shared["cache_read_tokens"] or self._shared["cache_write_tokens"]:
                usage.update(cache_read_tokens=self._shared["cache_read_tokens"],
                             cache_write_tokens=self._shared["cache_write_tokens"])
            if self._shared["labelled"]:
                usage["by_stage"] = {name: {**counts, "elapsed_ms": round(counts["elapsed_ms"], 3)}
                                     for name, counts in sorted(self._shared["stages"].items())}
            # Answered calls only (a failed call's model is unknown); tokens are standard-equivalent.
            if self._shared.get("models"):
                usage["by_model"] = {name: dict(counts) for name, counts in sorted(self._shared["models"].items())}
            return usage
