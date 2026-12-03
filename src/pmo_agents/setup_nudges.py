"""What a new organization should do next to get Ondatrace working, as specific nudges for Today.

Each nudge is a fact about this org's own data with the one thing to do about it and a link that
goes there -- "Jira project PLAT has no dates", not "consider adding dates". Ordered by how much each
step unlocks: connect a source, bring projects in, give Ondatrace dates and owners to reason about,
then the smaller gaps (budget, hours) from compute_optimization_suggestions. Nothing here judges how
a project is going; that's Today's attention queue.
"""

from __future__ import annotations

from dataclasses import dataclass

from pmo_agents import jira_import

# A Jira project where fewer than this share of issues have a due date gets a nudge.
DATED_SHARE = 0.5


@dataclass(frozen=True)
class Nudge:
    key: str      # stable, for tests and for remembering a dismissal later
    text: str
    action: str   # the link's label
    href: str
    external: bool = False


def _jira_project_dates(conn, org_id: str) -> list[dict]:
    """Each project synced from Jira: its key, site, and how many of its issues carry dates."""
    return [dict(r) for r in conn.execute(
        "SELECT p.id, p.project_name, oc.config->>'project_key' AS key, oc.config->>'site_url' AS site, "
        "  count(t.id) AS issues, count(t.due_date) AS dated, "
        "  count(t.planned_start_date) AS started "
        "FROM org_connectors oc JOIN projects p ON p.id = oc.project_id "
        "LEFT JOIN tasks t ON t.project_id = p.id AND t.external_source = oc.id::text "
        "WHERE oc.org_id = %s AND oc.connector_type = %s AND oc.enabled AND p.status = 'finalized' "
        "GROUP BY p.id, p.project_name, oc.config ORDER BY p.project_name",
        (org_id, jira_import.PROJECT_TYPE),
    ).fetchall()]


def _or_list(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]


def setup_nudges(
    conn, org_id: str, connected_count: int, automation_enabled: bool, sites: list[dict] | None = None,
    viewer_user_id: str | None = None, viewer_is_owner: bool = True,
) -> list[Nudge]:
    """viewer_*: whose Today this is. Someone who isn't an Owner is only asked to do what they can do
    themselves (connect their own accounts), never to connect what the Owner connects for everyone."""
    from pmo_agents import pilot_scope, pilot_setup
    from pmo_agents.meeting_agent.tools import is_meeting_analysis_enabled
    from pmo_agents.meeting_platforms.tools import org_connected_providers

    base = f"/orgs/{org_id}"
    nudges: list[Nudge] = []
    sites = jira_import.site_connections(conn, org_id) if sites is None else sites
    # Tools connect in the person's own Claude now, so no nudge sends anyone to connect one inside Ondatrace.
    in_claude = pilot_scope.paused("direct_connectors")

    # Meetings first: most of what changes in a project is said there, and each person connects their own.
    tools = pilot_setup.meeting_tools(conn, org_id)
    if not in_claude and viewer_user_id and tools and is_meeting_analysis_enabled(conn, org_id):
        if not org_connected_providers(conn, org_id).get(str(viewer_user_id), set()) & set(tools):
            names = _or_list([pilot_setup.MEETING_TOOLS[t] for t in tools])
            nudges.append(Nudge("connect-meetings", f"Connect {names} so Ondatrace can read your meetings. "
                                "Most project changes are said there first.", "Connect your meetings",
                                f"{base}/meetings"))

    if viewer_user_id and pilot_setup.work_role(conn, org_id, viewer_user_id) == "project_manager" and not conn.execute(
            "SELECT 1 FROM project_members m JOIN projects p ON p.id = m.project_id "
            "WHERE p.org_id = %s AND m.user_id = %s LIMIT 1", (org_id, viewer_user_id)).fetchone():
        nudges.append(Nudge("no-projects", "You're not set as running any project yet. Your Owner adds you on each "
                            "project's page, and then its issues show up here.", "See the projects",
                            f"{base}/projects"))

    if in_claude:
        if connected_count == 0 and viewer_user_id and not conn.execute(
                "SELECT 1 FROM mcp_grants WHERE org_id = %s AND user_id = %s AND revoked_at IS NULL LIMIT 1",
                (org_id, viewer_user_id)).fetchone():
            nudges.append(Nudge("connect-claude", "Ondatrace has nothing to read yet. Add Ondatrace in Claude, connect "
                                "your tools there, then ask Claude to check your projects.", "See how",
                                f"{base}/settings"))
    elif connected_count == 0:
        chosen = pilot_setup.chosen_sources(conn, org_id)
        if viewer_is_owner:
            where = (_or_list([pilot_setup.SOURCES[k].label for k in chosen if k in pilot_setup.SOURCES])
                     if chosen else "the tool where your plans live, like Jira")
            nudges.append(Nudge("connect-first", f"Ondatrace has nothing else to read yet. Connect {where} so it "
                                "can start.", "Connect a tool", f"{base}/sources"))
        else:
            own = [pilot_setup.SOURCES[k].label for k in (chosen or []) if k in pilot_setup.SOURCES
                   and pilot_setup.SOURCES[k].personal]
            if own:
                nudges.append(Nudge("connect-own", f"Connect your own {_or_list(own)} so Ondatrace can read your "
                                    "side of the work too.", "Connect your account", f"{base}/sources"))

    sites_with_projects = {
        r["site_id"] for r in conn.execute(
            "SELECT DISTINCT config->>'site_connector_id' AS site_id FROM org_connectors "
            "WHERE org_id = %s AND config ? 'site_connector_id'",
            (org_id,),
        ).fetchall()
    }
    for site in sites:
        if site["id"] not in sites_with_projects and not in_claude:
            nudges.append(Nudge(f"import-{site['id']}", "Jira is connected, but no projects are in Ondatrace yet. "
                                "Pick the ones to bring in.", "Import projects",
                                f"{base}/sources/jira/{site['id']}/import"))

    for p in _jira_project_dates(conn, org_id):
        jira_link = f"{p['site']}/browse/{p['key']}" if p["site"] and p["key"] else f"{base}/projects/{p['id']}"
        if p["issues"] and p["dated"] == 0:
            nudges.append(Nudge(
                f"dates-{p['id']}",
                f"Jira project {p['key']} ({p['project_name']}) has no dates, so Ondatrace can't tell when work is "
                "slipping. In Jira, add a start date, an end date and a milestone in the middle.",
                f"Open {p['key']} in Jira", jira_link, external=True,
            ))
        elif p["issues"] and p["dated"] / p["issues"] < DATED_SHARE:
            nudges.append(Nudge(
                f"dates-{p['id']}",
                f"Only {p['dated']} of {p['issues']} issues in Jira project {p['key']} have a due date. Add due dates "
                "to the issues that matter for the end date.",
                f"Open {p['key']} in Jira", jira_link, external=True,
            ))

    unowned = conn.execute(
        "SELECT p.id, p.project_name FROM projects p WHERE p.org_id = %s AND p.status = 'finalized' "
        "AND NOT EXISTS (SELECT 1 FROM project_members m WHERE m.project_id = p.id) ORDER BY p.project_name",
        (org_id,),
    ).fetchall()
    for p in unowned:
        nudges.append(Nudge(f"owner-{p['id']}", f"Nobody is set as running {p['project_name']}. Add who does, so "
                            "their Today shows its issues.", "Add people", f"{base}/projects/{p['id']}"))

    has_conversation_source = conn.execute(
        "SELECT 1 FROM org_connectors WHERE org_id = %s AND category = 'signal' AND enabled "
        "UNION ALL SELECT 1 FROM user_email_connections e JOIN user_orgs uo ON uo.user_id = e.user_id "
        "WHERE uo.org_id = %s LIMIT 1", (org_id, org_id),
    ).fetchone()
    if sites and not has_conversation_source and not in_claude:
        nudges.append(Nudge("connect-talk", "Ondatrace reads Jira, but not where people talk. Connect Slack or "
                            "your email so it catches promises and decisions made outside Jira.",
                            "Connect more", f"{base}/sources"))

    if not automation_enabled:
        nudges.append(Nudge("automation", "Automatic scans are off, so nothing updates on its own.",
                            "Turn them on", f"{base}/automation"))

    return nudges
