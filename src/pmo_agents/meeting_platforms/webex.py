"""Webex: each person's meeting transcripts.

Built from Webex's API documentation (2026-10-12), not yet tried against a real account. Webex writes a
transcript when Webex AI Assistant (or closed captions with recording) is on for a meeting; it appears
about an hour after the meeting ends. We list the person's transcripts (GET /v1/meetingTranscripts with
a from/to window, following the Link header's rel="next") and download each one's VTT with the person's
own token. Scope meeting:transcripts_read returns transcripts of the person's own meetings.

App setup (Webex for Developers, an Integration): scopes spark:people_read, meeting:schedules_read,
meeting:transcripts_read and spark:messages_write (follow-up messages sent from a finding, mcp_messages);
redirect URI <site>/oauth/meetings/webex/callback. See
docs/meeting_transcripts_setup.md.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import httpx

from pmo_agents.config import settings
from pmo_agents.connectors.read_http import safe_next
from pmo_agents.meeting_agent.ingest import vtt_to_text
from pmo_agents.meeting_platforms.base import (
    LOOKBACK_DAYS, MeetingPlatformAuthError, MeetingTranscript, MessageRefused, TranscriptBatch, on_host,
)

_ORIGIN = "https://webexapis.com"
_API = f"{_ORIGIN}/v1"
_SCOPES = "spark:people_read meeting:schedules_read meeting:transcripts_read spark:messages_write meeting:schedules_write"
_PAGE_SIZE = 100
_TIMEOUT = 30.0
_NEXT = re.compile(r'<([^>]+)>;\s*rel="next"')


def _parse_time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def _webex_time(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class WebexClient:
    def __init__(self, transport: httpx.BaseTransport | None = None):
        self.transport = transport

    @property
    def configured(self) -> bool:
        return bool(settings.webex_client_id and settings.webex_client_secret)

    def _client(self) -> httpx.Client:
        return httpx.Client(timeout=_TIMEOUT, transport=self.transport, follow_redirects=True)

    def build_authorize_url(self, state: str, redirect_uri: str) -> str:
        params = httpx.QueryParams({"client_id": settings.webex_client_id, "response_type": "code",
                                    "redirect_uri": redirect_uri, "scope": _SCOPES, "state": state})
        return f"{_API}/authorize?{params}"

    def _token(self, data: dict) -> dict:
        with self._client() as client:
            response = client.post(f"{_API}/access_token", data={
                **data, "client_id": settings.webex_client_id, "client_secret": settings.webex_client_secret})
        if response.is_error:
            raise MeetingPlatformAuthError(f"Webex refused the sign-in (HTTP {response.status_code}). Connect Webex again.")
        return response.json()

    def exchange_code_for_token(self, code: str, redirect_uri: str) -> dict:
        return self._token({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri})

    def refresh_access_token(self, refresh_token: str) -> dict:
        return self._token({"grant_type": "refresh_token", "refresh_token": refresh_token})

    def fetch_account_email(self, access_token: str) -> str | None:
        with self._client() as client:
            response = client.get(f"{_API}/people/me", headers={"Authorization": f"Bearer {access_token}"})
        emails = response.json().get("emails") if response.is_success else None
        return emails[0] if emails else None

    def list_transcripts_batch(self, access_token: str, checkpoint: dict | None, *, now: datetime) -> TranscriptBatch:
        headers = {"Authorization": f"Bearer {access_token}"}
        if checkpoint and checkpoint.get("next"):
            url, params = safe_next(checkpoint["next"], _ORIGIN, "/v1/meetingTranscripts"), None
        else:
            url = f"{_API}/meetingTranscripts"
            # Webex rejects microseconds and "+00:00" (HTTP 400); it wants 2026-10-12T13:50:28Z.
            params = {"from": _webex_time(now - timedelta(days=LOOKBACK_DAYS)), "to": _webex_time(now),
                      "max": _PAGE_SIZE}
        transcripts = []
        with self._client() as client:
            response = client.get(url, params=params, headers=headers)
            if response.status_code in (401, 403):
                raise MeetingPlatformAuthError("Webex no longer accepts this connection. Connect Webex again.")
            response.raise_for_status()
            for item in response.json().get("items") or []:
                if item.get("status", "available") != "available" or not on_host(
                        item.get("vttDownloadLink"), "webex.com", "webexapis.com"):
                    continue
                download = client.get(item["vttDownloadLink"], headers=headers)
                if download.is_error:
                    continue
                text = vtt_to_text(download.text)
                if not text.strip():
                    continue
                transcripts.append(MeetingTranscript(
                    external_id=str(item.get("id")),
                    title=item.get("meetingTopic") or "Webex meeting",
                    occurred_at=_parse_time(item.get("startTime")) or now,
                    text=text, attendees=[], source_url=None,
                ))
            match = _NEXT.search(response.headers.get("link", ""))
        return TranscriptBatch(transcripts, {"next": match.group(1)} if match else None)

    def send_message(self, access_token: str, to_email: str, text: str) -> str:
        """Send one direct message as the person, by email. Returns Webex's message id. Raises MessageRefused
        on a 4xx (not sent); a timeout or 5xx raises httpx errors (delivery unknown)."""
        with self._client() as client:
            response = client.post(f"{_API}/messages", headers={"Authorization": f"Bearer {access_token}"},
                                   json={"toPersonEmail": to_email, "text": text})
        if response.status_code in (401, 403):
            raise MessageRefused("Webex didn't allow this message. Connect Webex again so Ondatrace can send messages.")
        if 400 <= response.status_code < 500:
            raise MessageRefused(f"Webex refused the message (HTTP {response.status_code}). Check the recipient's address.")
        response.raise_for_status()
        message_id = (response.json() or {}).get("id")
        if not message_id:
            raise ValueError("Webex did not return a message id.")
        return str(message_id)


    def create_meeting(self, access_token: str, title: str, agenda: str, start: datetime, duration: int, invitees: list[str]) -> dict:
        """Create on the signed-in host's account and request Webex email invitations."""
        with self._client() as client:
            response = client.post(f"{_API}/meetings", headers={"Authorization": f"Bearer {access_token}"},
                json={"title": title, "agenda": agenda, "start": _webex_time(start),
                      "end": _webex_time(start + timedelta(minutes=duration)), "timezone": "UTC",
                      "invitees": [{"email": email} for email in invitees], "sendEmail": True})
        if 400 <= response.status_code < 500:
            raise MessageRefused("Webex refused to schedule this meeting. Check your host account and reconnect with meeting scheduling permission.")
        response.raise_for_status()
        body = response.json()
        if not body.get("id") or not on_host(body.get("webLink"), "webex.com"):
            raise ValueError("Webex returned an incomplete meeting receipt.")
        return {"id": str(body["id"]), "join_url": body["webLink"]}
