"""What Today, an item's page and the Sources page show around their own content: the sources
summary and freshness, the analysis status, why an item was removed, tool updates waiting, and the
organization's time zone. Shared by webapp/routes/daily_focus.py, attention_actions.py and
sources_page.py, so none of them reaches into another's private helpers."""

from __future__ import annotations



from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Request

from pmo_agents.schedule.sources import source_name
from pmo_agents import analysis_window, tool_updates, write_back
from pmo_agents.portfolio_intelligence.attention import (
    contradiction_headline,
)






from pmo_agents import jira_import, source_freshness, slack_sources
from pmo_agents.calendar_sync.tools import (
    fetch_signal_connections_for_user as fetch_calendar_signal_connections_for_user,
)
from pmo_agents.connectors.tools import list_org_connectors
from pmo_agents.connectors.native_signals import PERSONAL_SIGNAL_TYPES
from pmo_agents.email_sync.tools import (
    fetch_signal_connections_for_user,
)
from webapp import queries


def org_zone(conn, org_id: str) -> ZoneInfo:
    """The org's timezone, the one place Today's routes read it. An unknown name (only possible by
    hand in the database) falls back to UTC rather than failing the page."""
    row = conn.execute("SELECT timezone FROM orgs WHERE id = %s", (org_id,)).fetchone()
    try:
        return ZoneInfo((row or {}).get("timezone") or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def analysis_context(request: Request, conn, org_id: str, viewer: str) -> dict:
    """When Today was last prepared and, for those who may spend on it, what a refresh would cost.
    Reading it costs nothing: no model call happens until someone presses Refresh."""
    status = analysis_window.status(conn, org_id, viewer)
    can_refresh = analysis_window.can_refresh(conn, org_id, request.state.org_membership)
    from pmo_agents.config import settings
    # With server AI off, the person's own Claude does the analysis: no schedule, refresh or cost to show.
    context = {"analysis": status, "can_refresh_analysis": can_refresh,
               "server_analysis": settings.server_ai_enabled}
    from pmo_agents import usage_meter
    m = request.state.org_membership
    context["usage_meter"] = usage_meter.cached_snapshot(
        conn, org_id, can_see_money=bool(m.get("is_owner") or m.get("is_admin")))
    if settings.server_ai_enabled and can_refresh and status["scheduled"] and not status["running"]:
        from pmo_agents.worker.limits import llm_call_allowance
        context["refresh_estimate"] = analysis_window.estimate(conn, org_id)
        context["ai_calls_left"] = llm_call_allowance(conn, org_id, datetime.now(timezone.utc))
    return context


def removed_notice(request: Request, conn, org_id: str, finding_id: str | None, user: dict) -> dict | None:
    """The finding just taken off Today, for the "removed ... Undo?" notice. Only a finding that is
    no longer open, and that this member may see (the same rule as Today), qualifies -- so the
    parameter can't be used to read another headline."""
    if not finding_id or not can_act(request, conn, org_id, "finding", finding_id, user):
        return None
    row = conn.execute(
        "SELECT * FROM portfolio_findings WHERE id = %s AND org_id = %s AND status <> 'open'",
        (finding_id, org_id),
    ).fetchone()
    if row is None or row["status"] not in REMOVED_BECAUSE:
        return None
    headline = row["headline"]
    if row["finding_type"] == "contradiction":
        headline = contradiction_headline(conn, org_id, dict(row)) or headline
    return {"id": str(row["id"]), "headline": headline, "because": REMOVED_BECAUSE[row["status"]]}


REMOVED_BECAUSE = {
    "dismissed": "you marked it not important",
    "resolved": "you marked it resolved",
    "acknowledged": "you acknowledged it",
}


def add_tool_updates(conn, org_id: str, user: dict, items: list[dict]) -> None:
    """Gives each proposal card its tool_update (tool_updates.option_for): offer, connect, view only."""
    for item in items:
        proposal = item.get("proposal") if isinstance(item, dict) else None
        if proposal:
            item["tool_update"] = tool_updates.option_for(conn, org_id, str(user["id"]), dict(proposal))


def sources_context(conn, org_id: str, user: dict) -> dict:
    """The source connections Today summarizes and the Sources page lists: the org's signal
    connectors (Slack) plus the viewing user's own email and calendar connections."""
    signal_connectors = [
        {
            "id": str(item["id"]),
            "workspace_key": slack_sources.workspace_key(item),
            "workspace_name": (item.get("credentials") or {}).get("team_name") or "Slack workspace",
            "channel_id": (item.get("config") or {}).get("channel_id"),
            "source_name": (
                item.get("display_name")
                or (item.get("credentials") or {}).get("team_name")
                or item.get("connector_type")
            ),
            "channel_name": (item.get("config") or {}).get("channel_name"),
            "is_private": bool((item.get("config") or {}).get("is_private")),
            # A Teams sign-in that hasn't picked its channel yet.
            "needs_teams_channel": item.get("connector_type") == "teams_signal"
                                   and not (item.get("config") or {}).get("channel_id"),
            "enabled": bool(item.get("enabled")),
            "connector_type": item.get("connector_type"),
            "personal": bool((item.get("config") or {}).get("owner_user_id")),
            "import_in_progress": bool(item.get("signal_sync_checkpoint")),
            "can_recover_import": bool(item.get("signal_sync_checkpoint") and item.get("enabled")
                                       and item.get("connector_type") in PERSONAL_SIGNAL_TYPES
                                       and str((item.get("config") or {}).get("owner_user_id")) == str(user["id"])),
        }
        for item in list_org_connectors(conn, org_id, category="signal")
        if not (item.get("config") or {}).get("owner_user_id") or str(item["config"]["owner_user_id"]) == str(user["id"])
    ]
    calendar_connections = fetch_calendar_signal_connections_for_user(conn, org_id, user["id"])
    email_connections = fetch_signal_connections_for_user(conn, org_id, user["id"])
    jira_sites = jira_import.site_connections(conn, org_id)
    # Tools connected from a project's own Sources page (a Jira project, a Slack channel), not
    # counting the per-project connectors a Jira site import makes, which the site already counts.
    project_tools = conn.execute(
        "SELECT count(*) AS n FROM org_connectors WHERE org_id = %s AND enabled AND category IN ('ppm', 'comms') "
        "AND NOT (config ? 'site_connector_id')",
        (org_id,),
    ).fetchone()["n"]
    fresh = connection_freshness(conn, org_id, signal_connectors, email_connections, calendar_connections, jira_sites)
    slack = slack_sources.summary(conn, org_id, signal_connectors, fresh["by_id"])
    meeting_providers = [r["provider"] for r in conn.execute(
        "SELECT DISTINCT c.provider FROM meeting_platform_connections c "
        "JOIN meeting_platform_sync_states s ON s.connection_id = c.id AND s.org_id = %s AND s.enabled "
        "WHERE c.user_id = %s UNION SELECT 'microsoft' AS provider FROM user_calendar_connections c "
        "JOIN meeting_transcript_sync_states s ON s.connection_id = c.id AND s.org_id = %s AND s.enabled "
        "WHERE c.user_id = %s AND c.provider = 'microsoft' AND c.transcripts_enabled ORDER BY provider",
        (org_id, user["id"], org_id, user["id"]),
    ).fetchall()]
    return {
        "slack": slack,
        "meeting_providers": [{"microsoft": "Microsoft Teams", "zoom": "Zoom", "webex": "Webex",
                               "google_meet": "Google Meet"}.get(p, p) for p in meeting_providers],
        "freshness": fresh["by_id"],
        "source_problems": fresh["problems"],
        "signal_connectors": signal_connectors,
        "connected_signal_types": {item["connector_type"] for item in signal_connectors if item["enabled"]},
        "calendar_connections": calendar_connections,
        "email_connections": email_connections,
        "jira_sites": jira_sites,
        "jira_write_back": write_back.write_back_enabled(conn, org_id, "jira"),
        # The one count Today and Sources both show, so they can't disagree.
        "connected_count": sum(1 for c in signal_connectors if c["enabled"] and c["connector_type"] != "slack_signal")
                           + int(bool(slack["connected_count"])) + len(email_connections)
                           + len(calendar_connections) + len(jira_sites) + project_tools + int(bool(meeting_providers)),
    }


def connection_freshness(conn, org_id: str, signal_connectors, email_connections, calendar_connections,
                      jira_sites) -> dict:
    """Per source card, whether its checks are working (pmo_agents/source_freshness.py), and the
    sources that need a person, for a line on Today. A Jira site stands for its imported projects."""
    automation = bool((queries.get_org(conn, org_id) or {}).get("automation_enabled"))   # for sites never checked
    site_projects: dict[str, list[str]] = {j["id"]: [] for j in jira_sites}
    if site_projects:
        for r in conn.execute(
            "SELECT id, config->>'site_connector_id' AS site FROM org_connectors "
            "WHERE org_id = %s AND enabled AND config->>'site_connector_id' = ANY(%s)",
            (org_id, list(site_projects)),
        ).fetchall():
            site_projects[r["site"]].append(str(r["id"]))
    named = (
        [(c["id"], source_name(c["connector_type"])) for c in signal_connectors if c["enabled"]]
        + [(str(c["id"]), "Gmail" if c["provider"] == "google" else "Outlook") for c in email_connections]
        + [(str(c["id"]), "Google Calendar" if c["provider"] == "google" else "Microsoft Calendar")
           for c in calendar_connections]
    )
    keys = [k for k, _ in named] + [k for ids in site_projects.values() for k in ids]
    entries = source_freshness.for_org(conn, org_id, keys)
    by_id = {k: entries[k] for k, _ in named}
    for site_id, ids in site_projects.items():
        by_id[site_id] = source_freshness.worst([entries[k] for k in ids]) or entries.get(site_id) or {
            "state": "never" if automation else "off", "last_success_at": None, "new_items": None}
    problems = list(dict.fromkeys(name for key, name in named + [(j["id"], "Jira") for j in jira_sites]
                if by_id.get(key, {}).get("state") in source_freshness.NEEDS_A_PERSON
                and not (name == "Slack" and "not_in_channel" in (by_id.get(key, {}).get("error") or ""))))
    return {"by_id": by_id, "problems": problems}


def can_act(request, conn, org_id: str, item_type: str, item_id: str, user: dict) -> bool:
    """Whether the signed-in member may act on the item (AttentionView's rule), so a hidden item
    can't be acted on by posting its id directly."""
    from webapp.org_access import attention_view
    return attention_view(request, conn, org_id, user).can_see(item_type, item_id)

