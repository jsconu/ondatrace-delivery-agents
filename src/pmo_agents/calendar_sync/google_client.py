"""The only module that talks to Google's own OAuth/Calendar APIs -- mirrors
connectors/slack_client.py's exact Protocol-based seam: everything downstream (the OAuth routes,
calendar_sync/tools.py) depends only on the CalendarClient protocol, so tests substitute a fake
without ever making a real HTTP call.

Confirmed against Google's own OAuth 2.0 (developers.google.com/identity/protocols/oauth2/
web-server) and Calendar API v3 (developers.google.com/calendar/api/v3/reference/events) docs
directly (2026-09-08), not from memory -- re-verify if this stops working, since vendor APIs can
drift. Calendar API v3 wraps a real HTTP error (e.g. a 404 on a deleted event) in a normal
non-2xx status, so raise_for_status() alone is the right check here -- unlike Slack, there's no
separate in-band {"ok": bool} envelope to additionally inspect.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import httpx

from pmo_agents.calendar_sync.base import CalendarEvent
from pmo_agents.calendar_sync.errors import CalendarAuthError, CalendarEventNotFoundError
from pmo_agents.config import settings

_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN_URL = "https://oauth2.googleapis.com/token"
_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"
_EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/primary/events"

# calendar.events covers both push (create/update) and pull (list) against the primary calendar;
# email is requested alongside it so fetch_account_email can show which real account got connected.
_SCOPES = "https://www.googleapis.com/auth/calendar.events email"


class GoogleCalendarClient:
    @property
    def configured(self) -> bool:
        """Whether this deployment has the provider's app credentials. Without them, sending someone
        to sign in only shows the provider's own "missing client_id" error page."""
        return bool(settings.google_calendar_client_id and settings.google_calendar_client_secret)

    def build_authorize_url(self, state: str, redirect_uri: str) -> str:
        # access_type=offline + prompt=consent are what reliably get a refresh_token back, even on
        # a reconnect where the user already granted consent once before.
        params = httpx.QueryParams(
            {
                "client_id": settings.google_calendar_client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": _SCOPES,
                "access_type": "offline",
                "prompt": "consent",
                "state": state,
            }
        )
        return f"{_AUTHORIZE_URL}?{params}"

    def exchange_code_for_token(self, code: str, redirect_uri: str) -> dict:
        with httpx.Client(timeout=30.0) as client:
            response = client.post(
                _TOKEN_URL,
                data={
                    "code": code,
                    "client_id": settings.google_calendar_client_id,
                    "client_secret": settings.google_calendar_client_secret,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
        response.raise_for_status()
        return response.json()

    def refresh_access_token(self, refresh_token: str) -> dict:
        with httpx.Client(timeout=30.0) as client:
            response = client.post(
                _TOKEN_URL,
                data={
                    "refresh_token": refresh_token,
                    "client_id": settings.google_calendar_client_id,
                    "client_secret": settings.google_calendar_client_secret,
                    "grant_type": "refresh_token",
                },
            )
        if response.status_code >= 400:
            raise CalendarAuthError(f"Google token refresh failed: {response.text}")
        # Google's own refresh response typically omits refresh_token (the original stays valid) --
        # tools.py::get_valid_access_token keeps the existing one on file when this key is absent.
        return response.json()

    def fetch_account_email(self, access_token: str) -> str | None:
        headers = {"Authorization": f"Bearer {access_token}"}
        with httpx.Client(timeout=30.0) as client:
            response = client.get(_USERINFO_URL, headers=headers)
        response.raise_for_status()
        return response.json().get("email")

    def list_upcoming_events(self, access_token: str, since: datetime | None) -> list[CalendarEvent]:
        headers = {"Authorization": f"Bearer {access_token}"}
        params = {"singleEvents": "true", "orderBy": "startTime"}
        time_min = since or datetime.now()
        params["timeMin"] = time_min.strftime("%Y-%m-%dT%H:%M:%SZ")
        with httpx.Client(timeout=30.0) as client:
            response = client.get(_EVENTS_URL, headers=headers, params=params)
        response.raise_for_status()
        items = response.json().get("items", [])
        events = []
        for item in items:
            start = item.get("start", {})
            start_str = start.get("date") or (start.get("dateTime") or "")[:10]
            if not start_str:
                continue
            events.append(
                CalendarEvent(
                    external_id=item["id"], source_url=item.get("htmlLink"),
                    title=item.get("summary", "(untitled event)"),
                    start_date=date.fromisoformat(start_str),
                    organizer=item.get("organizer", {}).get("email"),
                    description=item.get("description"),
                )
            )
        return events

    def create_event(self, access_token: str, title: str, event_date: date) -> str:
        headers = {"Authorization": f"Bearer {access_token}"}
        body = _all_day_body(title, event_date)
        with httpx.Client(timeout=30.0) as client:
            response = client.post(_EVENTS_URL, headers=headers, json=body)
        response.raise_for_status()
        return response.json()["id"]

    def update_event(self, access_token: str, external_event_id: str, title: str, event_date: date) -> None:
        headers = {"Authorization": f"Bearer {access_token}"}
        body = _all_day_body(title, event_date)
        with httpx.Client(timeout=30.0) as client:
            response = client.patch(f"{_EVENTS_URL}/{external_event_id}", headers=headers, json=body)
        if response.status_code == 404:
            raise CalendarEventNotFoundError(external_event_id)
        response.raise_for_status()


def _all_day_body(title: str, event_date: date) -> dict:
    # Google's all-day events use start.date/end.date (not dateTime); end.date is EXCLUSIVE, so a
    # true one-day milestone event needs end = start + 1 day, per the Calendar API's own docs.
    return {
        "summary": title,
        "start": {"date": event_date.isoformat()},
        "end": {"date": (event_date + timedelta(days=1)).isoformat()},
    }

