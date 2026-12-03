"""The contract every meeting platform adapter honors (Zoom, Webex, Google Meet)."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from pmo_agents.calendar_sync.base import MeetingTranscript, TranscriptBatch

__all__ = [
    "LOOKBACK_DAYS",
    "MESSAGE_LIMITS",
    "PROVIDERS",
    "MeetingPlatformAuthError",
    "MeetingPlatformClient",
    "MeetingTranscript",
    "MessageRefused",
    "TranscriptBatch",
]

# How far back the first pull looks, and the rolling window every later pull re-reads.
LOOKBACK_DAYS = 14

PROVIDERS = {"zoom": "Zoom", "webex": "Webex", "google_meet": "Google Meet"}

# Platforms that can also send a person's direct message, and the longest message each accepts.
MESSAGE_LIMITS = {"zoom": 1024, "webex": 7000}


def on_host(url: str | None, *domains: str) -> bool:
    """Whether a provider-supplied link is HTTPS on one of the provider's own domains -- checked
    before a person's token is sent to it, so a bad link can never carry the token elsewhere."""
    from urllib.parse import urlsplit
    if not url:
        return False
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and not parts.username and any(host == d or host.endswith("." + d) for d in domains)


class MeetingPlatformAuthError(Exception):
    """The provider refused the stored credentials; the person needs to connect again. The message
    is safe to show and never carries tokens or response bodies."""


class MessageRefused(Exception):
    """The provider answered a send with a definite refusal (HTTP 4xx), so nothing was delivered and the
    person may fix the cause and send again. Timeouts and 5xx answers are not refusals: delivery is unknown."""


class MeetingPlatformClient(Protocol):
    @property
    def configured(self) -> bool:
        """Whether this deployment has the provider's app credentials."""
        ...

    def build_authorize_url(self, state: str, redirect_uri: str) -> str: ...

    def exchange_code_for_token(self, code: str, redirect_uri: str) -> dict:
        """{"access_token", "refresh_token"?, "expires_in"?}"""
        ...

    def refresh_access_token(self, refresh_token: str) -> dict: ...

    def fetch_account_email(self, access_token: str) -> str | None: ...

    def list_transcripts_batch(self, access_token: str, checkpoint: dict | None, *, now: datetime) -> TranscriptBatch:
        """One bounded page of finished transcripts from the last LOOKBACK_DAYS before `now`.
        checkpoint: the provider paging state a previous batch returned, or None to start the window.
        The batch's checkpoint is None once the window is complete."""
        ...
