"""How fresh each connected source is, read from the worker's own run records (job_runs).

A quiet source and a broken one look the same from the evidence alone: nothing new arrives. This
tells them apart for each connector or personal connection:

- "ok": the latest check succeeded ("checked 12 minutes ago, nothing new" or "3 new").
- "failing": the latest check failed; the last good one is shown with it.
- "reconnect": the person's sign-in has been revoked or expired.
- "stale": checks succeed but the last one is older than expected (the worker may be stopped).
- "off": the organization's automatic checks are turned off.
- "never": no check has run yet.
- "paused": a personal email/calendar connection the worker does not read, because its owner belongs to more than
  one organization and hasn't chosen which one it is read into (pmo_agents/personal_source_orgs.py).
- "elsewhere": a personal connection read into another of the owner's organizations, not this one.

job_runs is kept for 30 days, so a source not checked in that time reads as "never".
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

# The jobs that check a source, keyed by the scope_key they record (a connector or connection id).
SYNC_JOBS = ("connector_sync", "connector_sync_triggered", "email_pull", "calendar_pull")

# A check is expected every 15 (connectors) or 30 (mail, calendar) minutes; this leaves room for a
# slow tick before calling a source stale.
STALE_AFTER = timedelta(hours=2)

# What each sync reports as new, by result key. Not tasks_updated: a Jira sync re-reads every issue,
# so that count is the project's size, not what changed.
_NEW_KEYS = ("tasks_created", "comms_created", "messages_created", "pulled")


def _new_items(result: dict) -> int | None:
    counts = [result[k] for k in _NEW_KEYS if isinstance(result.get(k), int)]
    return sum(counts) if counts else None


def freshness(conn, org_id: str, scope_keys: list[str], *, automation_enabled: bool = True,
              now: datetime | None = None) -> dict[str, dict]:
    """scope key -> {"state", "last_success_at", "last_attempt_at", "new_items", "error", "consecutive_failures"}.
    consecutive_failures counts the failed checks since the last good one; the worker retries less often once it grows
    (worker/runner.py backoff_delay)."""
    now = now or datetime.now(timezone.utc)
    keys = [str(k) for k in scope_keys]
    out = {k: {"state": "off" if not automation_enabled else "never", "last_success_at": None,
               "last_attempt_at": None, "new_items": None, "error": None, "consecutive_failures": 0} for k in keys}
    if not keys:
        return out
    rows = conn.execute(
        """
        WITH runs AS (
            SELECT scope_key, status, finished_at, result, error,
                   row_number() OVER (PARTITION BY scope_key ORDER BY finished_at DESC) AS n
            FROM job_runs
            WHERE org_id = %s AND job_name = ANY(%s) AND scope_key = ANY(%s)
              AND NOT (result ? 'skipped')
        )
        SELECT latest.scope_key, latest.status, latest.finished_at, latest.result, latest.error,
               (SELECT max(finished_at) FROM runs ok WHERE ok.scope_key = latest.scope_key
                  AND ok.status = 'succeeded' AND coalesce(ok.result->>'status', '') <> 'reauth_required')
                 AS last_success_at,
               (SELECT count(*) FROM runs f WHERE f.scope_key = latest.scope_key AND f.status = 'failed'
                  AND f.finished_at > coalesce((SELECT max(finished_at) FROM runs ok2 WHERE ok2.scope_key = latest.scope_key
                        AND ok2.status = 'succeeded' AND coalesce(ok2.result->>'status', '') <> 'reauth_required'),
                        '-infinity'::timestamptz)) AS failures_since_success
        FROM runs latest WHERE latest.n = 1
        """,
        (org_id, list(SYNC_JOBS), keys),
    ).fetchall()
    for r in rows:
        result = r["result"] if isinstance(r["result"], dict) else {}
        entry = out[r["scope_key"]]
        entry.update(last_success_at=r["last_success_at"], last_attempt_at=r["finished_at"])
        if r["status"] == "failed":
            entry.update(state="failing", error=(r["error"] or "")[:200] or None,
                         consecutive_failures=int(r["failures_since_success"] or 0))
        elif result.get("status") == "reauth_required":
            entry["state"] = "reconnect"
        else:
            entry["new_items"] = _new_items(result)
            stale = r["last_success_at"] is not None and now - r["last_success_at"] > STALE_AFTER
            entry["state"] = "stale" if stale else "ok"
        if not automation_enabled and entry["state"] in ("ok", "stale"):
            entry["state"] = "off"
    return out




def _is_uuid(value) -> bool:
    try:
        uuid.UUID(str(value))
        return True
    except ValueError:
        return False


def paused_personal_connections(conn, connection_ids: list[str]) -> set[str]:
    """Personal email/calendar connections nothing reads: the owner is in several organizations and hasn't chosen one
    for it (pmo_agents/personal_source_orgs.py, the same rule the worker's scope query uses)."""
    from pmo_agents.personal_source_orgs import reading_orgs
    ids = [str(i) for i in connection_ids if _is_uuid(i)]   # connector and site keys pass through untouched
    return {key for key, target in reading_orgs(conn, ids).items() if target is None}


# Two questions about a source, answered here for every caller:
# - does a person need to fix it (Today's line, a reconnect prompt)? Never-checked and switched-off sources don't;
# - may evidence from it be out of date (anything an assistant or a finding says)? Those two do.
NEEDS_A_PERSON = frozenset({"failing", "reconnect", "paused", "stale"})
MAY_BE_INCOMPLETE = NEEDS_A_PERSON | {"never", "off"}


def for_org(conn, org_id: str, scope_keys: list[str]) -> dict[str, dict]:
    """freshness() for one organization, reading its automation setting and marking personal connections that are
    paused or read into another organization. The one entry point callers use."""
    row = conn.execute("SELECT automation_enabled FROM orgs WHERE id = %s", (org_id,)).fetchone()
    automation = bool(row and row["automation_enabled"])
    return mark_paused_personal(conn, freshness(conn, org_id, scope_keys, automation_enabled=automation), org_id)


def mark_paused_personal(conn, entries: dict[str, dict], org_id: str | None = None) -> dict[str, dict]:
    """Personal connections nothing reads become "paused"; with org_id, ones read into a different organization become
    "elsewhere" (with reads_into, that organization's name). Old run history is kept for context."""
    from pmo_agents.personal_source_orgs import reading_orgs
    ids = [k for k in entries if _is_uuid(k)]
    for key, target in reading_orgs(conn, ids).items():
        if target is None:
            entries[key] = {**entries[key], "state": "paused"}
        elif org_id and target["org_id"] != str(org_id):
            entries[key] = {**entries[key], "state": "elsewhere", "reads_into": target["org_name"]}
    return entries


def worst(entries: list[dict]) -> dict | None:
    """The one entry that most needs a person, for a card that stands for several sources (a Jira
    site's imported projects)."""
    order = {"failing": 0, "reconnect": 1, "paused": 2, "stale": 3, "never": 4, "off": 5, "elsewhere": 6, "ok": 7}
    return min(entries, key=lambda e: order.get(e["state"], 9)) if entries else None
