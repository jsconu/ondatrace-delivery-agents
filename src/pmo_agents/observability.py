"""Crash reporting via Sentry -- shared by the web app (webapp/main.py) and every CLI-invoked
agent entry point (each cli.py's own `if __name__ == "__main__":` guard), so there's one place
that decides how Sentry gets configured rather than ~16 nearly-identical, hand-copied init() calls
that could quietly drift out of sync with each other.

A no-op when SENTRY_DSN is unset -- sentry_sdk.init() with a None/blank dsn is the SDK's own
documented way of disabling itself, same shape as every other optional integration in this app
(verified directly: the resulting client has transport=None, and capture_exception() returns None).

For a CLI process specifically, no extra wrapping code is needed beyond calling init_sentry() once,
early -- sentry_sdk's own default (always-on) integrations already do the rest, confirmed by
forcing a real uncaught crash in a throwaway script and inspecting what actually got sent:
ExcepthookIntegration patches sys.excepthook to capture any exception that crashes the process
uncaught (the original traceback still prints to stderr and the exit code is unchanged --
automation that checks exit codes sees exactly the same failure as before), and AtexitIntegration
flushes the pending event to Sentry before the short-lived process actually exits.
"""

from __future__ import annotations

import sentry_sdk

from pmo_agents.config import settings
from pmo_agents.telemetry_privacy import before_send, drop_transaction, ContentFreeTransport


def init_sentry(component: str) -> None:
    """component: a short tag identifying which process this is (e.g. "webapp", "cli:risk_agent")
    -- set as a Sentry tag so a crash from the Digest Agent's scheduled cron run is distinguishable
    from a Risk Agent scan or a web request in the same Sentry project, without needing a separate
    Sentry project per process."""
    sentry_sdk.init(
        dsn=settings.sentry_dsn, environment=settings.app_env, send_default_pii=False,
        include_local_variables=False, max_request_body_size="never",
        before_send=before_send, before_send_transaction=drop_transaction,
        traces_sample_rate=0.0, profiles_sample_rate=0.0, auto_session_tracking=False,
        enable_logs=False, transport=ContentFreeTransport,
    )
    sentry_sdk.set_tag("component", component)

