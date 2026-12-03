"""Fail-fast readiness check for an unsupervised Ondatrace design-partner deployment.

Usage:
    python scripts/pilot_preflight.py [--send-test-email you@example.com]

--send-test-email actually sends one email through the configured SMTP server, which proves
password-reset email can be delivered rather than only that it is configured.

Some things can't be checked from here (a real sign-in to each provider, a sync bringing real data
in); the script lists them at the end as manual steps.

The script never prints secrets. Exit code 0 means the deployment passed the required pilot checks;
exit code 1 means at least one blocking item needs attention.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from urllib.parse import urlsplit

# Run as `python scripts/pilot_preflight.py`, which puts scripts/ -- not the repository root -- first on
# the import path, and webapp/ is not part of the installed package. Add the root explicitly so
# project modules resolve the same way they do under pytest (the same fix as
# scripts/railway_predeploy.py).
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from cryptography.fernet import Fernet

from pmo_agents.config import settings
from pmo_agents.db import get_conn
from pmo_agents.site_health import pending_migrations
from webapp.terms import TERMS_TEXT, TERMS_VERSION


def _ok(message: str) -> None:
    print(f"[PASS] {message}")


def _warn(message: str) -> None:
    print(f"[WARN] {message}")


def _fail(failures: list[str], message: str) -> None:
    failures.append(message)
    print(f"[FAIL] {message}")


MANUAL_CHECKS = (
    "Sign in to each source this partner will connect with a real account, through Connect on Sources "
    "or Your accounts, and see it listed as connected.",
    "Wait for one automatic check and see 'Checked <time>' on that source's Sources card; then change "
    "something in the source and see it arrive.",
    "Disconnect and reconnect one source, and confirm Ondatrace stops and resumes reading it.",
    "Use 'Forgot password' with a test account and receive the email.",
    "Sign in as two users with different access and confirm neither sees the other's personal sources.",
    "Verify the web and worker run the same tested commit and the intended SERVER_AI_ENABLED value; "
    "this check inspects only the process in which it runs.",
    "Confirm the named support backup has accepted coverage; run the outage/weekend and 24-hour "
    "response drills, including delivery/bounce verification and an independent fallback monitor.",
    "In the approved Claude workspace, triage a long fictional update, approve its proposal in the "
    "web app, publish a review, and reopen that exact review ID as a second PM in a fresh session.",
)


def _check_routing(failures: list[str]) -> None:
    """Per-stage models (AI_STAGE_MODELS): known stages, priced models, and each provider's key."""
    from pmo_agents.llm_router import STAGES, light_model, main_model, spec, stage_models
    unknown = sorted(set(settings.ai_stage_models or {}) - set(STAGES))
    if unknown:
        _fail(failures, f"AI_STAGE_MODELS names unknown stages {unknown}; use one of {list(STAGES)}.")
    routed = stage_models()
    if routed:
        _ok("Stage models: " + ", ".join(f"{stage} -> {model}" for stage, model in routed.items()))
    in_use = {main_model(), light_model(), *routed.values()}
    if settings.ai_portfolio_fast_model:
        in_use.add(spec(settings.ai_portfolio_fast_model))
    unpriced = sorted(m for m in in_use if not m.startswith("simulated:") and m not in settings.llm_model_prices)
    if unpriced:
        _fail(failures, f"No price for {unpriced} in LLM_MODEL_PRICES: costs and budgets would be wrong.")
    if any(m.startswith("openai:") for m in in_use) and not settings.openai_api_key:
        _fail(failures, "An OpenAI model is routed but OPENAI_API_KEY is missing.")
    if (routed.get("industry_watch") or main_model()).startswith("openai:"):
        _fail(failures, "Industry watch is routed to OpenAI, but it needs Anthropic's web search.")


def _check_ai_mode(failures: list[str]) -> None:
    if not settings.server_ai_enabled:
        _ok("Server-funded AI is disabled in this process; provider keys and AI budgets are not required.")
        _warn("Unstructured sources wait for explicit customer-assistant triage; this is not unattended reading.")
        return
    from pmo_agents.llm_router import light_model, main_model, simulated
    if simulated():
        _fail(failures, f"AI is simulated (main {main_model()}, light {light_model()}): partners would see "
                        "rule-based stand-in findings. Set AI_MAIN_MODEL and AI_LIGHT_MODEL to real models "
                        "(or remove them for the defaults) on both the web and worker services.")
    else:
        _ok(f"Real AI models are configured (main {main_model()}, light {light_model()}).")
    if not settings.anthropic_api_key:
        _fail(failures, "ANTHROPIC_API_KEY is missing.")
    else:
        _ok("Anthropic API key is configured.")
    _check_routing(failures)


def _check_support_contacts(failures: list[str]) -> None:
    from pmo_agents.support import product_help
    public = product_help(email=settings.support_email, portal_url=settings.support_portal_url)
    if not (public["support_email"] or public["portal_url"]):
        _fail(failures, "Set a valid SUPPORT_EMAIL or HTTPS SUPPORT_PORTAL_URL for an application outage.")
    elif not public["support_email"] and urlsplit(public["portal_url"]).hostname == urlsplit(settings.app_base_url).hostname:
        _fail(failures, "The only support portal uses the app's host; configure an independent outage contact.")
    contacts = [settings.support_primary_email.strip(), settings.support_backup_email.strip()]
    if not all(product_help(email=email)["support_email"] for email in contacts):
        _fail(failures, "Set valid SUPPORT_PRIMARY_EMAIL and SUPPORT_BACKUP_EMAIL escalation contacts.")
    elif contacts[0].casefold() == contacts[1].casefold():
        _fail(failures, "Primary and backup support contacts must be distinct; confirm actual staffed coverage.")
    else:
        _ok("Distinct primary and backup support contacts are configured; coverage still needs human verification.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Readiness check for a design-partner deployment.")
    parser.add_argument("--send-test-email", metavar="ADDRESS",
                        help="send one real email through SMTP to prove delivery works")
    args = parser.parse_args(argv)
    failures: list[str] = []

    if settings.app_env == "local":
        _fail(failures, "APP_ENV is still 'local'; production cookies would not be Secure.")
    else:
        _ok(f"APP_ENV={settings.app_env!r}")

    _check_ai_mode(failures)
    _check_support_contacts(failures)

    if not settings.encryption_key:
        _fail(failures, "ENCRYPTION_KEY is missing; connector credentials must not be stored unencrypted.")
    else:
        try:
            Fernet(settings.encryption_key.encode("utf-8"))
            _ok("Credential encryption key is valid.")
        except Exception:
            _fail(failures, "ENCRYPTION_KEY is present but is not a valid Fernet key.")

    if not settings.csrf_protection_enabled:
        _fail(failures, "CSRF protection is disabled.")
    else:
        _ok("CSRF protection is enabled.")

    if not settings.rate_limiting_enabled:
        _fail(failures, "Rate limiting is disabled.")
    else:
        _ok("Rate limiting is enabled.")

    from pmo_agents.notifications.email import default_email_sender
    smtp_ready = default_email_sender().configured
    if not smtp_ready:
        _fail(
            failures,
            "Outbound email (Gmail API or SMTP) is incomplete; unsupervised users cannot recover "
            "passwords by email.",
        )
    else:
        _ok("Outbound password-reset email is configured.")

    if not settings.sentry_dsn:
        _fail(failures, "SENTRY_DSN is not configured; crashes and a stopped worker would go unnoticed.")
    else:
        _ok("Sentry is configured.")

    if not TERMS_VERSION:
        _fail(failures, "TERMS_VERSION is empty.")
    else:
        _ok(f"Terms version is {TERMS_VERSION}.")

    required_notice_fragments = [
        "do not upload passwords",
        "ai-generated findings",
        "system of record",
        "ai model provider",
    ]
    notice = " ".join(TERMS_TEXT.lower().split())
    for fragment in required_notice_fragments:
        if fragment not in notice:
            _fail(failures, f"Terms are missing a required warning: {fragment!r}")
    if all(fragment in notice for fragment in required_notice_fragments):
        _ok("Data and AI limitations are explicit in the terms.")

    required_tables = [
        "users",
        "user_orgs",
        "user_consents",
        "password_reset_tokens",
        "state_change_proposals",
        "portfolio_findings",
        "work_actors",
        "discovered_work",
        "project_aliases",
        "project_evidence_links",
        "support_cases",
        "support_case_notifications",
        "assistant_triage_entries",
        "assistant_meeting_triage_entries",
        "portfolio_review_revisions",
    ]
    try:
        with get_conn() as conn:
            missing = []
            for table in required_tables:
                row = conn.execute("SELECT to_regclass(%s) AS relation", (f"public.{table}",)).fetchone()
                if row is None or row["relation"] is None:
                    missing.append(table)
            if missing:
                _fail(failures, "Database migrations are incomplete; missing: " + ", ".join(missing))
            else:
                _ok("Database includes the current pilot/discovery schema.")
            waiting = pending_migrations(conn)
            if waiting:
                _fail(failures, "Database changes are waiting: " + ", ".join(waiting))
            else:
                _ok("Every database change this code ships has been applied.")
            if not conn.execute("SELECT 1 FROM users WHERE is_operator LIMIT 1").fetchone():
                _fail(failures, "No operator account exists; health alerts would go to nobody.")
            else:
                _ok("Health alerts have an operator to go to.")
            ticked = conn.execute(
                "SELECT 1 FROM job_runs WHERE started_at > now() - interval '15 minutes' "
                "AND job_name NOT LIKE '%%\\_manual' LIMIT 1"
            ).fetchone()
            if not ticked:
                _fail(failures, "The background worker hasn't run anything in 15 minutes; unattended runs and health alerts are off.")
            else:
                _ok("The background worker is running.")
            support_tick = conn.execute(
                "SELECT 1 FROM job_runs WHERE job_name='support_escalations' AND status='succeeded' "
                "AND started_at > now() - interval '15 minutes' LIMIT 1"
            ).fetchone()
            if not support_tick:
                _fail(failures, "No successful support escalation tick in 15 minutes; a general worker heartbeat is insufficient.")
            else:
                _ok("The support escalation job succeeded within 15 minutes; verify delivery separately.")
            from pmo_agents.worker.limits import monthly_budget_usd
            pilots = [dict(r) for r in conn.execute(
                "SELECT id, name, automation_enabled, timezone, analysis_mode, analysis_time FROM orgs "
                "WHERE is_pilot ORDER BY name").fetchall()]
            no_budget = [r["name"] for r in pilots if settings.server_ai_enabled
                         and monthly_budget_usd(conn, str(r["id"])) is None]
            if no_budget:
                # A paid pilot spends real money on every analysis; an uncapped one is a blocking item.
                _fail(failures, "Pilot organizations with no monthly AI budget (their AI spend isn't capped): "
                      + ", ".join(no_budget) + ". Set one with `python -m webapp.cli set-ai-limits`.")
            elif pilots and settings.server_ai_enabled:
                _ok("Every pilot organization has a monthly AI budget.")
            for r in pilots:
                problems = []
                if not r["automation_enabled"] and settings.server_ai_enabled:
                    problems.append("automation is off, so nothing is analyzed")
                if (r["timezone"] or "UTC") == "UTC" and settings.server_ai_enabled:
                    problems.append("timezone is still UTC, so the daily analysis runs at the wrong local hour")
                if problems:
                    _warn(f"Pilot organization {r['name']!r}: " + "; ".join(problems) + ".")
                elif settings.server_ai_enabled:
                    _ok(f"Pilot organization {r['name']!r}: automation on, analysis "
                        f"{r['analysis_mode'].replace('_', ' ')} at {str(r['analysis_time'])[:5]} {r['timezone']}.")
                else:
                    _ok(f"Pilot organization {r['name']!r}: customer-assisted reading; structured checks and support remain separate.")
    except Exception as exc:
        _fail(failures, f"Database readiness check failed: {type(exc).__name__}: {exc}")

    if args.send_test_email:
        sent = default_email_sender().send([args.send_test_email], "Ondatrace pilot preflight",
                                           "This is a test email from Ondatrace's pilot preflight. No action needed.")
        if not sent:
            _fail(failures, "Sending a test email failed; see the log line for the reason.")
        else:
            _ok(f"A test email was accepted for {args.send_test_email}; check it arrived.")
    else:
        _warn("Email delivery wasn't tested; rerun with --send-test-email you@example.com to send one.")

    oauth_sets = {
        "Google Workspace (one app)": settings.google_client_id and settings.google_client_secret,
        "Microsoft 365 (one app)": settings.microsoft_client_id and settings.microsoft_client_secret,
        "Atlassian (Jira)": settings.atlassian_client_id and settings.atlassian_client_secret,
        "Slack": settings.slack_client_id and settings.slack_client_secret,
        "Google Calendar": settings.google_calendar_client_id and settings.google_calendar_client_secret,
        "Microsoft Calendar": settings.microsoft_calendar_client_id and settings.microsoft_calendar_client_secret,
        "Gmail": settings.google_gmail_client_id and settings.google_gmail_client_secret,
        "Outlook Mail": settings.microsoft_gmail_client_id and settings.microsoft_gmail_client_secret,
    }
    configured = [name for name, ready in oauth_sets.items() if ready]
    if configured:
        _ok("Configured connector OAuth providers: " + ", ".join(configured))
    else:
        _warn("No connector OAuth providers are configured; pilots will rely on pasted/manual signals.")

    print()
    print("Not checked by this script; do these by hand before inviting a partner:")
    for step in MANUAL_CHECKS:
        print(f"  - {step}")
    if settings.server_ai_enabled:
        print("  - Run one approved-data daily analysis with real AI and review every resulting Today item before sharing it.")
    else:
        print("  - Verify source backlog and age remain visible when nobody uses Claude. Do not enable server AI for this drill.")

    print()
    if failures:
        print(f"Pilot preflight FAILED with {len(failures)} blocking item(s).")
        return 1
    print("Pilot preflight automated checks PASSED. The manual launch gates above remain required.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
