"""Source health for assistants: how complete is what Ondatrace knows right now?

A project status built from a Jira site that stopped syncing three days ago looks exactly like one built from fresh
data. This turns the worker's run records (source_freshness.py) into something an assistant must not miss: for each
source the person is allowed to know about, whether its checks are working, when it last succeeded, and a plain
statement of whether evidence from it may be incomplete. Results also carry one overall verdict, so a summary can say
"this may be out of date" instead of presenting a partial picture as the whole one.

What is shown, and to whom:
- Project sources (Jira, ...) are each tied to one project. A person limited to some projects sees only the sources of
  their own projects, so a source's existence never reveals another project. Organization-wide channels (not yet
  assigned to a project) are shown only to people who can see the whole organization.
- Email and calendar connections are personal: only the viewer's own are listed.
- Raw error text is never returned. Failures are mapped to a short plain reason; the provider's message can contain
  channel names, account details or tokens' shape.
"""
from __future__ import annotations

from datetime import datetime

from pmo_agents import source_freshness
from pmo_agents.portfolio_intelligence.attention_view import _member_scope
from pmo_agents.worker.runner import BACKOFF_AFTER

INCOMPLETE = source_freshness.MAY_BE_INCOMPLETE

_STATE_TEXT = {
    "ok": "Checks are working.",
    "failing": "The most recent check failed.",
    "reconnect": "The sign-in was revoked or has expired; it needs to be reconnected.",
    "stale": "Checks have not succeeded recently.",
    "never": "No check has completed yet.",
    "off": "Automatic checks are turned off, so this is only as current as the last manual update.",
    "paused": ("Not being read: this account belongs to several organizations and hasn't chosen which one this "
               "connection is read into (Sources page). Nothing from it after the last successful check is included."),
    "elsewhere": "Read into another organization this account belongs to, so it isn't part of this organization's evidence.",
}

def _kind(connector_type: str) -> str:
    from pmo_agents.schedule.sources import source_name
    return source_name(connector_type)


def plain_reason(state: str, error: str | None, failures: int = 0) -> str:
    """A short reason from a state and the provider's error, without repeating the error itself. After several failed
    checks in a row the worker retries less often, and says so."""
    reason = _reason(state, error)
    if state == "failing" and failures >= BACKOFF_AFTER:
        reason += " Ondatrace is retrying less often until this is fixed."
    return reason


def _reason(state: str, error: str | None) -> str:
    text = (error or "").lower()
    if state == "failing":
        if any(k in text for k in ("403", "forbidden", "permission", "not_authed", "access denied", "insufficient")):
            return "Insufficient access: the connected account can't read this source."
        if "not_in_channel" in text or "channel" in text:
            return "The Slack channel isn't shared with Ondatrace."
        if any(k in text for k in ("401", "token", "expired", "invalid_auth", "unauthorized")):
            return "The sign-in was rejected; it may need to be reconnected."
        if any(k in text for k in ("429", "rate limit", "timeout", "timed out", "503", "502", "500")):
            return "The source was unavailable or limiting requests."
    return _STATE_TEXT.get(state, "Status unknown.")


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def source_health(conn, org_id: str, viewer_user_id: str, project_id: str | None = None) -> dict:
    """Health of the sources this person may know about; with project_id, only that project's sources."""
    scope = _member_scope(conn, org_id, viewer_user_id)   # None: whole organization; a set: their projects only
    entries: list[tuple[str, str, str | None, str | None]] = []   # (scope key, kind, project name, scope label)
    for row in conn.execute(
        "SELECT c.id, c.connector_type, c.category, p.id AS project_id, p.project_name FROM org_connectors c "
        "LEFT JOIN projects p ON p.id = c.project_id WHERE c.org_id = %s AND c.enabled AND c.category <> 'site' "
        "ORDER BY p.project_name NULLS LAST, c.connector_type",
        (org_id,),
    ).fetchall():
        if row["category"] == "signal":
            # An organization-wide channel feeds evidence not yet assigned to any project: only people who can
            # see the whole organization may know it exists, and it is not part of a single project's picture.
            if scope is not None or project_id:
                continue
            entries.append((str(row["id"]), _kind(row["connector_type"]), None, None))
            continue
        pid = str(row["project_id"])
        if (scope is not None and pid not in scope) or (project_id and pid != str(project_id)):
            continue
        entries.append((str(row["id"]), _kind(row["connector_type"]), row["project_name"], pid))
    if not project_id:   # personal connections belong to the person, not to a project
        for table, label in (("user_email_connections", "Email"), ("user_calendar_connections", "Calendar")):
            for row in conn.execute(f"SELECT id, provider FROM {table} WHERE user_id = %s ORDER BY provider",
                                    (viewer_user_id,)).fetchall():
                provider = "Google" if row["provider"] == "google" else "Microsoft"
                entries.append((str(row["id"]), f"{provider} {label.lower()} (yours)", None, None))

    fresh = source_freshness.for_org(conn, org_id, [e[0] for e in entries])
    sources = []
    for key, kind, project, _ in entries:
        f = fresh[key]
        sources.append({
            "source": kind, **({"project": project} if project else {}),
            "state": f["state"], "last_successful_check": _iso(f["last_success_at"]),
            "most_recent_attempt": _iso(f["last_attempt_at"]),
            "reason": plain_reason(f["state"], f.get("error"), f.get("consecutive_failures", 0)),
            "evidence_may_be_incomplete": f["state"] in INCOMPLETE,
        })
    behind = [s for s in sources if s["evidence_may_be_incomplete"]]
    saved = conn.execute(
        "SELECT count(*) AS n, max(source_received_at) AS last_at FROM host_evidence_submissions "
        "WHERE org_id = %s AND user_id = %s AND deleted_at IS NULL AND expires_at > now()", (org_id, viewer_user_id),
    ).fetchone() if not sources else None
    if not sources and saved and saved["n"]:
        # Claude-only accounts: the updates Claude saved are the sources.
        last = saved["last_at"].strftime("%b %d").replace(" 0", " ")
        warning = (f"Findings rest on {saved['n']} update{'' if saved['n'] == 1 else 's'} your Claude saved, the last on "
                   f"{last}. Anything your Claude didn't save isn't here, so do not describe this as a complete picture.")
    elif not sources:
        warning = ("No updates have been saved yet, so findings rest only on what was added by hand. "
                   "Do not describe them as a complete picture.")
    elif behind:
        warning = (f"{len(behind)} of {len(sources)} sources may be out of date or unreadable, so what Ondatrace knows "
                   "from them may be incomplete. Say so; do not present these findings as the full picture.")
    else:
        warning = None
    return {
        "evidence_complete": bool(sources) and not behind,
        "sources_checked": len(sources), "sources_needing_attention": len(behind),
        "warning": warning, "sources": sources,
    }


def summary(conn, org_id: str, viewer_user_id: str, project_id: str | None = None) -> dict:
    """The compact form attached to other results: the verdict and the sources that are behind, nothing else."""
    full = source_health(conn, org_id, viewer_user_id, project_id)
    return {
        "evidence_complete": full["evidence_complete"], "warning": full["warning"], "sources_checked": full["sources_checked"],
        "sources_needing_attention": [
            {k: s[k] for k in ("source", "project", "state", "last_successful_check", "reason") if k in s}
            for s in full["sources"] if s["evidence_may_be_incomplete"]],
    }
