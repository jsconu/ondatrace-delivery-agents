"""FakeCalendarClient -- mirrors FakeSlackClient's role exactly: lets webapp/calendar_sync tests
exercise real OAuth-connect, push, and pull logic without ever calling the real Google/Microsoft
API. One fake class serves BOTH providers (Google and Microsoft implement the identical
CalendarClient Protocol; the fake doesn't need two near-duplicate scripted versions of the same
in-memory behavior, unlike the real client modules which genuinely differ)."""

from __future__ import annotations

from datetime import date, datetime

from pmo_agents.calendar_sync.errors import CalendarAuthError, CalendarEventNotFoundError


class FakeCalendarClient:
    configured = True

    def __init__(self, should_fail_refresh: bool = False, should_fail_update: bool = False):
        self.should_fail_refresh = should_fail_refresh
        self.should_fail_update = should_fail_update
        self.scripted_events: list = []  # list[CalendarEvent]
        self.scripted_transcripts: list = []  # list[MeetingTranscript]
        self.transcript_list_calls: list[tuple[datetime | None, datetime | None]] = []
        self.created_events: list[dict] = []
        self.updated_events: list[dict] = []
        self.built_authorize_urls: list[tuple[str, str]] = []
        self.exchanged_codes: list[tuple[str, str]] = []
        self.refresh_calls: list[str] = []
        self.transcript_refresh_calls: list[str] = []
        self.transcript_authorize_urls: list[tuple[str, str]] = []
        self.transcript_exchanged_codes: list[tuple[str, str]] = []
        self._next_id = 0

    def _new_event_id(self) -> str:
        self._next_id += 1
        return f"evt_{self._next_id}"

    def build_authorize_url(self, state: str, redirect_uri: str) -> str:
        self.built_authorize_urls.append((state, redirect_uri))
        return f"https://calendar.example/oauth/authorize?state={state}&redirect_uri={redirect_uri}"

    def build_transcript_authorize_url(self, state: str, redirect_uri: str) -> str:
        self.transcript_authorize_urls.append((state, redirect_uri))
        return f"https://calendar.example/oauth/transcripts?state={state}&redirect_uri={redirect_uri}"

    def exchange_transcript_code_for_token(self, code: str, redirect_uri: str) -> dict:
        self.transcript_exchanged_codes.append((code, redirect_uri))
        return {"access_token": "fake-transcript-access", "refresh_token": "fake-transcript-refresh", "expires_in": 3600}

    def exchange_code_for_token(self, code: str, redirect_uri: str) -> dict:
        self.exchanged_codes.append((code, redirect_uri))
        return {"access_token": "fake-access-token", "refresh_token": "fake-refresh-token", "expires_in": 3600}

    def refresh_access_token(self, refresh_token: str) -> dict:
        self.refresh_calls.append(refresh_token)
        if self.should_fail_refresh:
            raise CalendarAuthError("simulated refresh failure -- reconnect required")
        return {"access_token": "fake-refreshed-token", "expires_in": 3600}

    def refresh_transcript_access_token(self, refresh_token: str) -> dict:
        self.transcript_refresh_calls.append(refresh_token)
        if self.should_fail_refresh:
            raise CalendarAuthError("simulated transcript refresh failure -- reconnect required")
        return {"access_token": "fake-transcript-refreshed", "refresh_token": "fake-transcript-refresh-2", "expires_in": 3600}

    def fetch_account_email(self, access_token: str) -> str | None:
        return "fake-user@example.com"

    def list_upcoming_events(self, access_token: str, since: datetime | None) -> list:
        return self.scripted_events

    def list_recent_transcripts(self, access_token: str, since: datetime | None, *, now=None) -> list:
        self.transcript_list_calls.append((since, now))
        return self.scripted_transcripts

    def list_recent_transcripts_batch(self, access_token: str, since, checkpoint=None, *, now=None, max_pages=None):
        from pmo_agents.calendar_sync.base import TranscriptBatch
        return TranscriptBatch(self.list_recent_transcripts(access_token, since, now=now), None)

    def create_event(self, access_token: str, title: str, event_date: date) -> str:
        event_id = self._new_event_id()
        self.created_events.append({"id": event_id, "title": title, "date": event_date})
        return event_id

    def update_event(self, access_token: str, external_event_id: str, title: str, event_date: date) -> None:
        if self.should_fail_update:
            raise CalendarEventNotFoundError(external_event_id)
        self.updated_events.append({"id": external_event_id, "title": title, "date": event_date})
