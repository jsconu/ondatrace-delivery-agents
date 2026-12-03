"""Is the live site healthy? Checked by the background worker every five minutes (worker job
site_health), so a broken deploy reaches a person instead of going unnoticed for hours.

Two checks of its own:
- the web app answers /healthz at settings.app_base_url;
- no database changes are waiting. A deploy that brings a migration the database hasn't had is
  held back by Railway's pre-deploy gate, and the site stays on its old version until someone
  applies it -- the exact silent failure seen on 2026-09-29.

The worker job also passes in what pmo_agents/worker/health.py finds wrong with the unattended runs
(jobs that keep failing, steps that failed inside a successful run, an org at its AI limit, work that
has stopped running), so one email covers everything an operator needs to act on.

Operators are emailed when a problem appears and again when everything is healthy again; a problem
that persists isn't re-sent every five minutes. The last result is kept in job_runs, so no table is
needed. Each new problem is also sent to Sentry when it is configured, so its alerting can page too.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Sequence

import httpx

from pmo_agents.config import settings
from pmo_agents.encryption import encryption_key_problem
from pmo_agents.notifications.email import default_email_sender

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "db" / "migrations"
JOB_NAME = "site_health"


def pending_migrations(conn) -> list[str]:
    """Migration files this code ships that the database hasn't applied yet."""
    applied = {r["filename"] for r in conn.execute("SELECT filename FROM schema_migrations").fetchall()}
    return sorted(p.name for p in MIGRATIONS_DIR.glob("*.sql") if p.name not in applied)


def _default_get(url: str) -> int:
    return httpx.get(url, timeout=10, follow_redirects=False).status_code


def find_problems(conn, http_get: Callable[[str], int] = _default_get) -> list[str]:
    """Plain-language problems, empty when healthy."""
    problems = []
    base = (settings.app_base_url or "").rstrip("/")
    if base:
        try:
            status = http_get(f"{base}/healthz")
        except Exception as exc:  # noqa: BLE001 -- any failure to reach the site is the finding itself
            problems.append(f"The site isn't answering at {base} ({type(exc).__name__}).")
        else:
            if status != 200:
                problems.append(f"The site's health check at {base}/healthz returned {status}.")
    key_problem = encryption_key_problem()
    if key_problem:
        problems.append(key_problem)
    waiting = pending_migrations(conn)
    if waiting:
        problems.append(
            "Database changes are waiting: " + ", ".join(waiting) + ". Website deploys will keep failing "
            "until they're applied (scripts/apply_production_migrations.py)."
        )
    return problems


def _previous_problems(conn) -> list[str]:
    row = conn.execute(
        "SELECT result FROM job_runs WHERE job_name = %s AND status = 'succeeded' "
        "ORDER BY started_at DESC LIMIT 1",
        (JOB_NAME,),
    ).fetchone()
    return list((row["result"] or {}).get("problems") or []) if row else []


def _operator_emails(conn) -> list[str]:
    return [r["email"] for r in conn.execute("SELECT email FROM users WHERE is_operator ORDER BY email").fetchall()]


def check_and_alert(
    conn, email_sender=None, http_get: Callable[[str], int] = _default_get, extra_problems: Sequence[str] = (),
) -> dict:
    email_sender = email_sender or default_email_sender()
    problems = find_problems(conn, http_get) + list(extra_problems)
    before = _previous_problems(conn)
    new = [p for p in problems if p not in before]
    recovered = bool(before) and not problems
    recipients = _operator_emails(conn)
    if new and recipients:
        email_sender.send(
            recipients, "Ondatrace needs attention",
            "The background worker found something that needs attention:\n\n"
            + "\n".join(f"- {p}" for p in problems)
            + "\n\nYou'll get another email when it's healthy again.",
        )
    if recovered and recipients:
        email_sender.send(recipients, "Ondatrace is healthy again", "The problem reported earlier has cleared.")
    if new:
        try:
            import sentry_sdk
            for p in new:
                sentry_sdk.capture_message(f"Health: {p}", level="error")
        except Exception:  # noqa: BLE001 -- Sentry is optional here
            pass
    return {"problems": problems, "alerted": bool(new and recipients), "recovered": recovered}
