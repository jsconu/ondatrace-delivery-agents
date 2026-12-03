"""Org listing/creation/settings, plus the onboarding-progress and experienced-org signals that
key off an org's own real data rather than a separate state table."""

from __future__ import annotations

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def list_orgs(conn) -> list[dict]:
    """Every org, unscoped -- used by the operator CLI (webapp/cli.py), which needs to see every
    org to grant a user access to one. The logged-in-user-facing GET /orgs route uses
    list_orgs_for_user instead."""
    rows = conn.execute("SELECT * FROM orgs ORDER BY name").fetchall()
    return [dict(r) for r in rows]


def list_orgs_for_user(conn, user_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT o.*, uo.is_owner FROM orgs o JOIN user_orgs uo ON uo.org_id = o.id "
        "WHERE uo.user_id = %s ORDER BY o.name",
        (user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def fetch_onboarding_progress(conn, org_id: str) -> dict:
    """Powers the Getting Started checklist -- three plain EXISTS checks against real data rather
    than a separate onboarding-state table, so the checklist can never drift out of sync with
    what's actually in the org (e.g. a project created via a route other than Intake still marks
    step 1 done). `connectors` isn't computed here at all -- there's no real connector adapter yet
    (only a fake/test one), so that step is a static "coming soon" notice in the template, not a
    checkable condition."""
    row = conn.execute(
        "SELECT "
        "EXISTS(SELECT 1 FROM projects WHERE org_id = %s) AS has_project, "
        "EXISTS(SELECT 1 FROM tasks t JOIN projects p ON p.id = t.project_id "
        "  WHERE p.org_id = %s) AS has_tasks, "
        "EXISTS(SELECT 1 FROM status_reports sr JOIN projects p ON p.id = sr.project_id "
        "  WHERE p.org_id = %s) AS has_scan",
        (org_id, org_id, org_id),
    ).fetchone()
    return dict(row)


def is_experienced_org(conn, org_id: str) -> bool:
    """A new-vs-experienced signal for the dynamic Today landing page (Phase 51): at least one
    project has reached a real milestone in its lifecycle (finalized or closed), not merely
    started. A project stuck in 'draft' (an Intake conversation never finished) does NOT count --
    mirrors fetch_onboarding_progress's own plain-EXISTS-check convention, no separate state table."""
    row = conn.execute(
        "SELECT EXISTS(SELECT 1 FROM projects WHERE org_id = %s AND status IN ('finalized', 'closed')) AS experienced",
        (org_id,),
    ).fetchone()
    return bool(row["experienced"])


def create_org(conn, name: str) -> str:
    """The first `orgs`-creating query function in this codebase (Phase 40) -- every prior org
    insert anywhere (test fixtures, seed scripts) was raw inline SQL. Needed now because
    self-service signup is the first real, non-operator, non-test path that creates an org."""
    row = conn.execute("INSERT INTO orgs (name) VALUES (%s) RETURNING id", (name,)).fetchone()
    return str(row["id"])


def get_org(conn, org_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM orgs WHERE id = %s", (org_id,)).fetchone()
    return dict(row) if row else None


def set_org_timezone(conn, org_id: str, timezone_name: str) -> dict:
    """The timezone the background worker's calendar schedules ("daily at 08:00") are evaluated
    in. Validated here against the IANA database, so a typo fails loudly at the command instead of
    quietly scheduling everything in UTC."""
    try:
        ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(
            f"unknown timezone {timezone_name!r}; use an IANA name such as 'America/Denver' or 'UTC'"
        ) from None
    result = conn.execute("UPDATE orgs SET timezone = %s WHERE id = %s", (timezone_name, org_id))
    if result.rowcount == 0:
        raise ValueError(f"no org found with id {org_id!r}")
    return {"org_id": org_id, "timezone": timezone_name}


def set_org_automation(conn, org_id: str, enabled: bool) -> dict:
    """Switches the background worker on or off for one org. Called from both the operator CLI
    (webapp/cli.py) and the Owner-facing automation settings page (webapp/routes/automation.py,
    Phase C); orgs that existed before this column did were switched off, so this is how an org
    is opted in."""
    result = conn.execute("UPDATE orgs SET automation_enabled = %s WHERE id = %s", (enabled, org_id))
    if result.rowcount == 0:
        raise ValueError(f"no org found with id {org_id!r}")
    return {"org_id": org_id, "automation_enabled": enabled}


def set_org_billing_exempt(conn, org_id: str, exempt: bool) -> dict:
    """CLI-only, like mark_org_pilot. An exempt org never sees checkout and Stripe never changes
    its agents; the operator grants them (free access, or billing by Stripe invoice)."""
    result = conn.execute("UPDATE orgs SET billing_exempt = %s WHERE id = %s", (exempt, org_id))
    if result.rowcount == 0:
        raise ValueError(f"no org found with id {org_id!r}")
    return {"org_id": org_id, "billing_exempt": exempt}


def mark_org_pilot(conn, org_id: str) -> dict:
    """The one and only way to set orgs.is_pilot -- CLI-only by design (webapp/main.py's
    BillingRequiredError block), matching every other admin action in this app. Fails closed with
    a clear error rather than silently no-op'ing if the org doesn't exist, so a typo'd --org-id
    is caught immediately instead of looking like it worked."""
    result = conn.execute("UPDATE orgs SET is_pilot = true WHERE id = %s", (org_id,))
    if result.rowcount == 0:
        raise ValueError(f"no org found with id {org_id!r}")
    return {"org_id": org_id, "is_pilot": True}
