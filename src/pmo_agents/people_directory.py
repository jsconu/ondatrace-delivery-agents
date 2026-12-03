"""People a member can address, so they don't have to look up email addresses elsewhere.

Combines the organization's members, the stakeholders recorded on a finding's projects, and the people on this
member's own synced emails and meetings. A personal email or meeting only ever contributes to its owner's list, so
one person's correspondents are never shown to another."""
from __future__ import annotations

import re

_ADDRESS = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
_NAMED = re.compile(r"^\s*\"?([^\"<]+?)\"?\s*<")
_AUTOMATED = re.compile(r"^(no-?reply|do-?not-?reply|notifications?|mailer-daemon|postmaster|bounce|calendar-notification)\b", re.I)

PROJECT_TEAM, STAKEHOLDER, ON_FINDING = "Project team", "Project stakeholder", "On this finding"
YOUR_EMAIL, YOUR_MEETINGS, ORGANIZATION = "Your email", "Your meetings", "Your organization"
_RANK = {PROJECT_TEAM: 0, ON_FINDING: 1, STAKEHOLDER: 2, YOUR_MEETINGS: 3, YOUR_EMAIL: 4, ORGANIZATION: 5}
MAX_PEOPLE = 200
_RECENT_MESSAGES = 1000
_RECENT_MEETINGS = 300


def _parsed(text) -> tuple[str, str | None] | None:
    """(address, display name) from "Priya Rao <priya@acme.com>" or a bare address."""
    found = _ADDRESS.search(str(text or ""))
    if not found:
        return None
    named = _NAMED.match(str(text))
    return found.group(0).lower(), named.group(1).strip() if named else None


def for_finding(conn, org: str, member: str, project_ids: list[str], evidence: list[dict]) -> list[dict]:
    """[{email, name, source, suggested}], best matches first. `suggested` people start out on the invite."""
    people: dict[str, dict] = {}
    counts: dict[str, int] = {}

    def add(address, name, source):
        if not address or _AUTOMATED.match(address):
            return
        counts[address] = counts.get(address, 0) + 1
        known = people.get(address)
        if known is None:
            people[address] = {"email": address, "name": name, "source": source}
            return
        known["name"] = known["name"] or name
        if _RANK[source] < _RANK[known["source"]]:
            known["source"] = source

    own = {r["email"].lower() for r in conn.execute("SELECT email FROM users WHERE id = %s", (member,)).fetchall()}
    for table in ("user_email_connections", "user_calendar_connections", "meeting_platform_connections"):
        own |= {r["provider_account_email"].lower() for r in conn.execute(
            f"SELECT provider_account_email FROM {table} WHERE user_id = %s AND provider_account_email IS NOT NULL",
            (member,)).fetchall()}

    for row in conn.execute("SELECT u.email FROM users u JOIN user_orgs m ON m.user_id = u.id WHERE m.org_id = %s", (org,)).fetchall():
        add(row["email"].lower(), None, ORGANIZATION)
    if project_ids:
        for row in conn.execute("SELECT DISTINCT u.email FROM project_members pm JOIN users u ON u.id = pm.user_id "
                                "JOIN user_orgs m ON m.user_id = u.id AND m.org_id = %s WHERE pm.project_id = ANY(%s::uuid[])",
                                (org, project_ids)).fetchall():
            add(row["email"].lower(), None, PROJECT_TEAM)
        for row in conn.execute("SELECT s.name, s.contact_info FROM project_stakeholders s JOIN projects p ON p.id = s.project_id "
                                "WHERE p.org_id = %s AND s.project_id = ANY(%s::uuid[])", (org, project_ids)).fetchall():
            info = row["contact_info"] or {}
            found = _parsed(info.get("email") if isinstance(info, dict) else None)
            if found:
                add(found[0], row["name"], STAKEHOLDER)
    for row in conn.execute("SELECT author, participants FROM inbox_messages WHERE org_id = %s AND owner_user_id = %s "
                            "ORDER BY created_at DESC LIMIT %s", (org, member, _RECENT_MESSAGES)).fetchall():
        for text in [row["author"], *(row["participants"] or [])]:
            found = _parsed(text)
            if found:
                add(found[0], found[1], YOUR_EMAIL)
    for row in conn.execute("SELECT attendees FROM meeting_records WHERE org_id = %s AND owner_user_id = %s "
                            "ORDER BY occurred_at DESC NULLS LAST LIMIT %s", (org, member, _RECENT_MEETINGS)).fetchall():
        for attendee in row["attendees"] or []:
            found = _parsed(attendee.get("email")) if isinstance(attendee, dict) else None
            if found:
                add(found[0], attendee.get("name"), YOUR_MEETINGS)

    # Whoever wrote the evidence behind this finding, matched by address or by the name we know them by.
    by_name = {p["name"].lower(): p for p in people.values() if p["name"]}
    for item in evidence or []:
        author = item.get("author")
        found = _parsed(author)
        match = people.get(found[0]) if found else by_name.get(str(author or "").strip().lower())
        if found and match is None:
            add(found[0], found[1], ON_FINDING)
        elif match is not None and _RANK[ON_FINDING] < _RANK[match["source"]]:
            match["source"] = ON_FINDING

    ordered = sorted((p for a, p in people.items() if a not in own),
                     key=lambda p: (_RANK[p["source"]], -counts[p["email"]], p["name"] or p["email"]))
    return [{**p, "suggested": p["source"] in (PROJECT_TEAM, ON_FINDING)} for p in ordered[:MAX_PEOPLE]]
