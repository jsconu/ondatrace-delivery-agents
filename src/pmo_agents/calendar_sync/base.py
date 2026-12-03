"""The shared contract both Google Calendar and Microsoft/Outlook (Graph) implementations honor.
One Protocol for both providers -- their REST shapes differ, but the contract pmo-agents actually
needs from either is identical (build an auth URL, exchange a code, refresh a token, list/create/
update events). Milestones are date-only (project_milestones.target_date has no time component),
so every event this package creates or updates is a real all-day event, never an invented
time-of-day.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol


@dataclass
class MeetingTranscript:
    external_id: str
    title: str
    occurred_at: datetime
    text: str
    attendees: list[dict]
    source_url: str | None = None


@dataclass
class TranscriptBatch:
    transcripts: list[MeetingTranscript]
    # Opaque provider paging state. None means the bounded scan window is complete.
    checkpoint: dict | None = None


@dataclass
class CalendarEvent:
    external_id: str
    title: str
    start_date: date
    organizer: str | None = None
    description: str | None = None
    source_url: str | None = None


class CalendarClient(Protocol):
    @property
    def configured(self) -> bool:
        """Whether this deployment has the provider's app credentials. Required: connect routes read it before sending
        anyone to the provider, and a client without it would send them to the provider's "missing client_id" page."""
        ...

    def build_authorize_url(self, state: str, redirect_uri: str) -> str: ...

    def exchange_code_for_token(self, code: str, redirect_uri: str) -> dict: ...

    def refresh_access_token(self, refresh_token: str) -> dict: ...

    def fetch_account_email(self, access_token: str) -> str | None: ...

    def list_upcoming_events(self, access_token: str, since: datetime | None) -> list[CalendarEvent]: ...

    def create_event(self, access_token: str, title: str, event_date: date) -> str:
        """Returns the new event's external id."""
        ...

    def update_event(self, access_token: str, external_event_id: str, title: str, event_date: date) -> None:
        """Raises CalendarEventNotFoundError if the event no longer exists on the provider side
        (e.g. the user deleted it externally) -- callers fall back to create_event, never silently
        drop the sync."""
        ...

