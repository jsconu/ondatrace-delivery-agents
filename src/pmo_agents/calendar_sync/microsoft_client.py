"""The only module that talks to Microsoft's own identity/Graph APIs -- mirrors google_client.py's
exact Protocol-based seam.

Confirmed against Microsoft's own identity platform v2.0 auth code flow
(learn.microsoft.com/entra/identity-platform/v2-oauth2-auth-code-flow) and Graph API v1.0 event
docs (learn.microsoft.com/graph/api/user-post-events) directly (2026-09-08), not from memory --
re-verify if this stops working, since vendor APIs can drift. Two real, confirmed differences
from Google worth calling out, not silently glossed over: (1) Microsoft's refresh response DOES
routinely include a new refresh_token that must replace the old one ("Refresh tokens aren't
revoked when used... you're expected to discard the old refresh token") -- unlike Google, whose
refresh response typically omits it; tools.py::get_valid_access_token persists whichever
refresh_token this module's response actually returns. (2) an all-day Graph event still uses the
dateTimeTimeZone shape (dateTime + timeZone) for start/end, just paired with isAllDay: true --
there's no separate date-only field the way Google's events.start.date is.

Uses the /common tenant (any Microsoft/organizational account), matching this integration's
account-agnostic stance -- same reasoning Slack's own OAuth used (any workspace, not one fixed
tenant). client_secret-based confidential-web-app auth, no PKCE -- a real, valid, simpler
Microsoft-documented flow for a server-side app that keeps its client_secret secure; PKCE is a
named, deferred hardening item, not solved here.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

import httpx

from pmo_agents.calendar_sync.base import CalendarEvent, MeetingTranscript, TranscriptBatch
from pmo_agents.meeting_agent.ingest import vtt_to_text
from pmo_agents.calendar_sync.errors import CalendarAuthError, CalendarEventNotFoundError
from pmo_agents.config import settings
from pmo_agents.connectors.read_http import safe_next

_TENANT = "common"
_AUTHORIZE_URL = f"https://login.microsoftonline.com/{_TENANT}/oauth2/v2.0/authorize"
_TOKEN_URL = f"https://login.microsoftonline.com/{_TENANT}/oauth2/v2.0/token"
_ME_URL = "https://graph.microsoft.com/v1.0/me"
_EVENTS_URL = "https://graph.microsoft.com/v1.0/me/events"
_CALENDAR_VIEW_URL = "https://graph.microsoft.com/v1.0/me/calendarView"
_ONLINE_MEETINGS_URL = "https://graph.microsoft.com/v1.0/me/onlineMeetings"
_GRAPH_ORIGIN = "https://graph.microsoft.com"
_CALENDAR_VIEW_PREFIX = "/v1.0/me/calendarView"
_TRANSCRIPT_CALENDAR_MAX_PAGES = 3

# offline_access is required to get a refresh_token at all; Calendars.ReadWrite covers both push
# and pull; User.Read covers the /me call used to fetch the connected account's own email.
_SCOPES = (
    "offline_access https://graph.microsoft.com/Calendars.ReadWrite "
    "https://graph.microsoft.com/User.Read"
)
_TRANSCRIPT_SCOPES = (
    _SCOPES
    + " https://graph.microsoft.com/OnlineMeetings.Read"
    + " https://graph.microsoft.com/OnlineMeetingTranscript.Read.All"
)


class MicrosoftCalendarClient:
    @property
    def configured(self) -> bool:
        """Whether this deployment has the provider's app credentials. Without them, sending someone
        to sign in only shows the provider's own "missing client_id" error page."""
        return bool(settings.microsoft_calendar_client_id and settings.microsoft_calendar_client_secret)

    def build_authorize_url(self, state: str, redirect_uri: str) -> str:
        params = httpx.QueryParams(
            {
                "client_id": settings.microsoft_calendar_client_id,
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "response_mode": "query",
                "scope": _SCOPES,
                "state": state,
            }
        )
        return f"{_AUTHORIZE_URL}?{params}"

    def build_transcript_authorize_url(self, state: str, redirect_uri: str) -> str:
        params = httpx.QueryParams(
            {
                "client_id": settings.microsoft_calendar_client_id,
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "response_mode": "query",
                "scope": _TRANSCRIPT_SCOPES,
                "state": state,
            }
        )
        return f"{_AUTHORIZE_URL}?{params}"

    def exchange_code_for_token(self, code: str, redirect_uri: str) -> dict:
        with httpx.Client(timeout=30.0) as client:
            response = client.post(
                _TOKEN_URL,
                data={
                    "client_id": settings.microsoft_calendar_client_id,
                    "client_secret": settings.microsoft_calendar_client_secret,
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                    "scope": _SCOPES,
                },
            )
        response.raise_for_status()
        return response.json()

    def exchange_transcript_code_for_token(self, code: str, redirect_uri: str) -> dict:
        with httpx.Client(timeout=30.0) as client:
            response = client.post(
                _TOKEN_URL,
                data={
                    "client_id": settings.microsoft_calendar_client_id,
                    "client_secret": settings.microsoft_calendar_client_secret,
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                    "scope": _TRANSCRIPT_SCOPES,
                },
            )
        response.raise_for_status()
        return response.json()

    def refresh_access_token(self, refresh_token: str) -> dict:
        with httpx.Client(timeout=30.0) as client:
            response = client.post(
                _TOKEN_URL,
                data={
                    "client_id": settings.microsoft_calendar_client_id,
                    "client_secret": settings.microsoft_calendar_client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                    "scope": _SCOPES,
                },
            )
        if response.status_code >= 400:
            raise CalendarAuthError(f"Microsoft token refresh failed: {response.text}")
        # Unlike Google, Microsoft's response here routinely carries a NEW refresh_token that
        # must replace the old one -- tools.py::get_valid_access_token handles this explicitly.
        return response.json()

    def refresh_transcript_access_token(self, refresh_token: str) -> dict:
        with httpx.Client(timeout=30.0) as client:
            response = client.post(
                _TOKEN_URL,
                data={
                    "client_id": settings.microsoft_calendar_client_id,
                    "client_secret": settings.microsoft_calendar_client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                    "scope": _TRANSCRIPT_SCOPES,
                },
            )
        if response.status_code >= 400:
            raise CalendarAuthError(f"Microsoft transcript token refresh failed: {response.text}")
        return response.json()

    def fetch_account_email(self, access_token: str) -> str | None:
        headers = {"Authorization": f"Bearer {access_token}"}
        with httpx.Client(timeout=30.0) as client:
            response = client.get(_ME_URL, headers=headers)
        response.raise_for_status()
        data = response.json()
        return data.get("mail") or data.get("userPrincipalName")

    def list_upcoming_events(self, access_token: str, since: datetime | None) -> list[CalendarEvent]:
        headers = {"Authorization": f"Bearer {access_token}"}
        time_min = since or datetime.now()
        params = {
            "$orderby": "start/dateTime",
            "$filter": f"start/dateTime ge '{time_min.strftime('%Y-%m-%dT%H:%M:%S')}'",
        }
        with httpx.Client(timeout=30.0) as client:
            response = client.get(_EVENTS_URL, headers=headers, params=params)
        response.raise_for_status()
        items = response.json().get("value", [])
        events = []
        for item in items:
            start = item.get("start", {})
            start_dt = start.get("dateTime")
            if not start_dt:
                continue
            events.append(
                CalendarEvent(
                    external_id=item["id"], source_url=item.get("webLink"),
                    title=item.get("subject") or "(untitled event)",
                    start_date=date.fromisoformat(start_dt[:10]),
                    organizer=item.get("organizer", {}).get("emailAddress", {}).get("address"),
                    description=item.get("bodyPreview"),
                )
            )
        return events

    def list_recent_transcripts_batch(
        self, access_token: str, since: datetime | None, checkpoint=None, *,
        now: datetime | None = None, max_pages: int = _TRANSCRIPT_CALENDAR_MAX_PAGES,
    ) -> TranscriptBatch:
        """Read one bounded batch of finished Teams transcripts from a fixed calendar window.

        A checkpoint is Graph's exact guarded calendarView nextLink plus loop-detection history.
        Callers persist it with the scan's original `now`; resuming never widens or shifts the
        seven-day window mid-scan.
        """
        if not 1 <= max_pages <= 100:
            raise ValueError("Transcript calendar page budget must be between 1 and 100")
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        start = since or (now - timedelta(days=7))
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        params = {
            "startDateTime": start.isoformat(),
            "endDateTime": now.isoformat(),
            "$top": "50",
            "$select": "id,subject,start,end,isOnlineMeeting,onlineMeeting,organizer,attendees,webLink",
        }
        if checkpoint is None:
            url = _CALENDAR_VIEW_URL
            page_params = params
            seen = []
        else:
            if (
                checkpoint.get("kind") != "calendar_view"
                or not isinstance(checkpoint.get("url"), str)
                or not isinstance(checkpoint.get("seen"), list)
            ):
                raise CalendarAuthError("Microsoft transcript paging state is invalid")
            url = safe_next(checkpoint["url"], _GRAPH_ORIGIN, _CALENDAR_VIEW_PREFIX)
            page_params = None
            seen = list(checkpoint["seen"])
            if len(seen) >= 10000:
                raise CalendarAuthError("Microsoft transcript calendar scan exceeded 10,000 pages")

        headers = {"Authorization": f"Bearer {access_token}"}
        results: list[MeetingTranscript] = []

        def read_event(client, event):
            join_url = (event.get("onlineMeeting") or {}).get("joinUrl")
            if not event.get("isOnlineMeeting") or not join_url:
                return
            end_raw = (event.get("end") or {}).get("dateTime")
            if end_raw:
                try:
                    end_dt = datetime.fromisoformat(end_raw.replace("Z", "+00:00"))
                    if end_dt.tzinfo is None:
                        end_dt = end_dt.replace(tzinfo=timezone.utc)
                    if end_dt > now:
                        return
                except ValueError:
                    return
            meeting_response = client.get(
                _ONLINE_MEETINGS_URL,
                headers=headers,
                params={"$filter": f"JoinWebUrl eq '{join_url.replace(chr(39), chr(39) * 2)}'"},
                follow_redirects=False,
            )
            if meeting_response.is_error or meeting_response.is_redirect:
                return
            meetings = meeting_response.json().get("value", [])
            if not meetings:
                return
            meeting_id = meetings[0].get("id")
            if not meeting_id:
                return
            transcript_response = client.get(
                f"{_ONLINE_MEETINGS_URL}/{quote(meeting_id, safe='')}/transcripts",
                headers=headers,
                follow_redirects=False,
            )
            if transcript_response.is_error or transcript_response.is_redirect:
                return
            attendees = []
            for attendee in event.get("attendees") or []:
                email = (attendee.get("emailAddress") or {}).get("address")
                name = (attendee.get("emailAddress") or {}).get("name")
                if email or name:
                    attendees.append({"name": name, "email": email})
            start_raw = (event.get("start") or {}).get("dateTime")
            try:
                occurred = datetime.fromisoformat((start_raw or now.isoformat()).replace("Z", "+00:00"))
                if occurred.tzinfo is None:
                    occurred = occurred.replace(tzinfo=timezone.utc)
            except ValueError:
                occurred = now
            for transcript in transcript_response.json().get("value", []):
                transcript_id = transcript.get("id")
                if not transcript_id:
                    continue
                content_url = (
                    f"{_ONLINE_MEETINGS_URL}/{quote(meeting_id, safe='')}/transcripts/"
                    f"{quote(transcript_id, safe='')}/content"
                )
                content = client.get(
                    content_url, headers={**headers, "Accept": "text/vtt"}, follow_redirects=False,
                )
                if content.status_code == 403:
                    try:
                        inner = content.json().get("error", {}).get("innerError", {}).get("code")
                    except ValueError:
                        inner = None
                    if inner == "SpeakerAttributionNotAllowed":
                        content = client.get(
                            content_url,
                            headers={**headers, "Accept": "application/vnd.microsoft.graph.transcript+text"},
                            follow_redirects=False,
                        )
                if content.is_error or content.is_redirect:
                    continue
                text = vtt_to_text(content.text).strip()
                if not text:
                    continue
                results.append(MeetingTranscript(
                    external_id=f"{meeting_id}:{transcript_id}",
                    title=event.get("subject") or "Teams meeting",
                    occurred_at=occurred,
                    text=text,
                    attendees=attendees,
                    source_url=event.get("webLink") or join_url,
                ))

        with httpx.Client(timeout=30.0) as client:
            for _ in range(max_pages):
                url = safe_next(url, _GRAPH_ORIGIN, _CALENDAR_VIEW_PREFIX)
                if url in seen:
                    raise CalendarAuthError("Microsoft calendar view repeated a page link")
                if len(seen) >= 10000:
                    raise CalendarAuthError("Microsoft transcript calendar scan exceeded 10,000 pages")
                seen.append(url)
                response = client.get(url, headers=headers, params=page_params, follow_redirects=False)
                if response.is_error or response.is_redirect:
                    raise CalendarAuthError(f"Microsoft calendar view read failed (HTTP {response.status_code})")
                data = response.json()
                if not isinstance(data, dict) or not isinstance(data.get("value", []), list):
                    raise CalendarAuthError("Microsoft calendar view returned an invalid page")
                for event in data.get("value", []):
                    if isinstance(event, dict):
                        read_event(client, event)
                next_url = data.get("@odata.nextLink")
                if not next_url:
                    return TranscriptBatch(results)
                # Graph's nextLink already carries the original window/query options.
                url = safe_next(next_url, _GRAPH_ORIGIN, _CALENDAR_VIEW_PREFIX)
                page_params = None

        return TranscriptBatch(
            results,
            checkpoint={"kind": "calendar_view", "url": url, "seen": seen},
        )

    def list_recent_transcripts(
        self, access_token: str, since: datetime | None, *, now: datetime | None = None,
    ) -> list[MeetingTranscript]:
        """Compatibility full-call boundary: bounded callers should use list_recent_transcripts_batch."""
        batch = self.list_recent_transcripts_batch(
            access_token, since, now=now, max_pages=_TRANSCRIPT_CALENDAR_MAX_PAGES,
        )
        if batch.checkpoint is not None:
            raise CalendarAuthError(
                f"Microsoft calendar view exceeded {_TRANSCRIPT_CALENDAR_MAX_PAGES} pages; "
                "transcript scan was not treated as complete"
            )
        return batch.transcripts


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
    # Graph all-day events still use the dateTimeTimeZone shape for start/end (date + midnight
    # time, isAllDay: true) rather than a separate date-only field -- end is exclusive, same as
    # Google, so a true one-day event needs end = start + 1 day.
    start = event_date.isoformat() + "T00:00:00"
    end = (event_date + timedelta(days=1)).isoformat() + "T00:00:00"
    return {
        "subject": title,
        "isAllDay": True,
        "start": {"dateTime": start, "timeZone": "UTC"},
        "end": {"dateTime": end, "timeZone": "UTC"},
    }

