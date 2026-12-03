"""Request-local transport hint, set only after the tool's normal audited scope denial.

A shared mutable value crosses the SDK's async tasks and worker threads; each HTTP request
creates and resets its own value. This never grants permission or selects which tools can write.
"""
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass
class ScopeChallenge:
    suggest_required: bool = False


current_challenge: ContextVar[ScopeChallenge | None] = ContextVar("mcp_scope_challenge", default=None)


def require_suggestions() -> None:
    challenge = current_challenge.get()
    if challenge is not None:
        challenge.suggest_required = True


SUGGEST_PERMISSION_GUIDANCE = (
    "To allow suggestions in Claude, open the Ondatrace connector in Claude, choose Disconnect, "
    "then Connect. On the fresh Ondatrace approval page, choose the intended organization, "
    "tick Suggest if offered, and choose Connect. Claude's Reconnect action may keep read-only access. "
    "If Suggest is missing or your team does not allow it, ask your Ondatrace administrator. "
    "After connecting, retry the action once. You can keep using read-only tools without upgrading."
)
