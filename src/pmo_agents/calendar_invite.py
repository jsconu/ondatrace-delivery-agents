"""Set up a follow-up meeting in the person's own calendar. Ondatrace fills in who to invite and why; the person
checks availability, picks the time and sends it from Outlook or Google Calendar, so Ondatrace creates and sends
nothing. The invite is written for people who have never heard of Ondatrace, so it says what needs discussing
and leaves out the product and how it reached this."""
from __future__ import annotations

import re
from urllib.parse import quote, urlencode
from uuid import UUID

from pmo_agents import outside_wording, people_directory
from pmo_agents.portfolio_intelligence.attention_view import AttentionView

LABELS = {"outlook": "Open in Outlook", "google": "Open in Google Calendar"}
MAX_TITLE, MAX_PURPOSE, MAX_INVITEES = 200, 1500, 20
_PERSONAL_MICROSOFT = ("outlook.com", "hotmail.com", "live.com", "msn.com")
_TABLES = ("user_calendar_connections", "user_email_connections")


def calendars(conn, member: str) -> list[dict]:
    """The calendars this person has connected, or both to choose from when they have connected neither."""
    connected = set()
    for table in _TABLES:
        for row in conn.execute(f"SELECT provider FROM {table} WHERE user_id = %s", (member,)).fetchall():
            connected.add({"microsoft": "outlook", "google": "google"}.get(row["provider"]))
    connected.discard(None)
    return [{"provider": p, "label": LABELS[p]} for p in LABELS if not connected or p in connected]


def _account(conn, member: str, provider: str) -> str | None:
    source = {"outlook": "microsoft", "google": "google"}[provider]
    for table in _TABLES:
        row = conn.execute(f"SELECT provider_account_email FROM {table} WHERE user_id = %s AND provider = %s",
                           (member, source)).fetchone()
        if row and row["provider_account_email"]:
            return row["provider_account_email"]
    return None


def url(provider: str, account_email: str | None, title: str, purpose: str, invitees: list[str]) -> str:
    """A link to a new, unsaved event. Neither provider documents its attendee parameter, so the card and page
    also keep the invitee list visible to paste."""
    people = ",".join(invitees)
    if provider == "google":
        query = {"action": "TEMPLATE", "text": title, "details": purpose, "add": people}
        if account_email:
            query["authuser"] = account_email
        return "https://calendar.google.com/calendar/render?" + urlencode(query, quote_via=quote)
    if provider != "outlook":
        raise ValueError("Choose Outlook or Google Calendar.")
    personal = (account_email or "").lower().rsplit("@", 1)[-1] in _PERSONAL_MICROSOFT
    base = ("https://outlook.live.com/calendar/0/action/compose" if personal
            else "https://outlook.office.com/calendar/action/compose")
    return base + "?" + urlencode({"rru": "addevent", "subject": title, "body": purpose, "to": people}, quote_via=quote)


def plan(conn, org: str, member: str, finding: str, detail: dict) -> dict:
    title, body = outside_wording.meeting(conn, org, detail)
    project_ids = [str(p["id"]) for p in detail.get("projects") or []]
    people = people_directory.for_finding(conn, org, member, project_ids, detail.get("evidence") or [])
    return {"title": title[:MAX_TITLE], "purpose": body[:MAX_PURPOSE], "people": people,
            "invitees": [p["email"] for p in people if p["suggested"]][:MAX_INVITEES], "calendars": calendars(conn, member)}


def link(conn, org: str, member: str, finding: str, provider: str, title: str, purpose: str, invitees: str) -> dict:
    if not AttentionView.for_member(conn, org, member).item("finding", str(UUID(finding))):
        raise PermissionError("Refresh Today to check your access to this finding.")
    if provider not in LABELS:
        raise ValueError("Choose Outlook or Google Calendar.")
    if not title.strip() or len(title) > MAX_TITLE or len(purpose) > MAX_PURPOSE:
        raise ValueError(f"Use a title up to {MAX_TITLE} characters and a purpose up to {MAX_PURPOSE:,}.")
    people = list(dict.fromkeys(e.strip() for e in re.split(r"[,;\s]+", invitees) if e.strip()))
    if len(people) > MAX_INVITEES or any(not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", e) for e in people):
        raise ValueError(f"Enter up to {MAX_INVITEES} email addresses, separated by commas.")
    return {"organization_id": org, "viewer_user_id": member, "provider": provider, "invitees": people,
            "url": url(provider, _account(conn, member, provider), title, purpose, people)}
