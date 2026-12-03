"""Deployment-wide guard for paid AI providers. Connected assistants reason in their own host."""
from pmo_agents.config import settings


class ServerAIDisabledError(RuntimeError):
    """An expected operator-selected pause with no provider request."""


def require_server_ai() -> None:
    if not settings.server_ai_enabled:
        raise ServerAIDisabledError(
            "Server AI is disabled. Use your connected assistant for analysis. "
            "Saved records, structured checks and support remain available."
        )
