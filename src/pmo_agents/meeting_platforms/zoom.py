"""Zoom: each person's cloud-recording transcripts.

Built from Zoom's API documentation (2026-10-12), not yet tried against a real account. Zoom writes an
audio transcript (a VTT file, recording_files[].file_type == "TRANSCRIPT") for a cloud-recorded meeting
when the account has cloud recording and "Audio transcript" turned on (Pro plan or higher). We list the
person's recordings (GET /v2/users/me/recordings, one page at a time over a date window of at most a
month) and download each transcript with the person's own token.

App setup (Zoom Marketplace, a General app, user-managed): scopes cloud_recording:read:list_user_recordings,
cloud_recording:read:list_recording_files and user:read:user, plus team_chat:write:user_message for
follow-up messages sent from a finding (mcp_messages); redirect URL
<site>/oauth/meetings/zoom/callback. Scopes are set on the app, not requested here. Other organizations
can sign in only once the app is published (Marketplace review) -- see docs/meeting_transcripts_setup.md.
"""

from __future__ import annotations

import base64
from datetime import datetime, timedelta

import httpx

from pmo_agents.config import settings
from pmo_agents.meeting_agent.ingest import vtt_to_text
from pmo_agents.meeting_platforms.base import (
    LOOKBACK_DAYS, MeetingPlatformAuthError, MeetingTranscript, MessageRefused, TranscriptBatch, on_host,
)

_AUTHORIZE_URL = "https://zoom.us/oauth/authorize"
_TOKEN_URL = "https://zoom.us/oauth/token"
_API = "https://api.zoom.us/v2"
_PAGE_SIZE = 30
_TIMEOUT = 30.0


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class ZoomClient:
    def __init__(self, transport: httpx.BaseTransport | None = None):
        self.transport = transport

    @property
    def configured(self) -> bool:
        return bool(settings.zoom_client_id and settings.zoom_client_secret)

    def _client(self) -> httpx.Client:
        return httpx.Client(timeout=_TIMEOUT, transport=self.transport, follow_redirects=True)

    def build_authorize_url(self, state: str, redirect_uri: str) -> str:
        params = httpx.QueryParams({"response_type": "code", "client_id": settings.zoom_client_id,
                                    "redirect_uri": redirect_uri, "state": state})
        return f"{_AUTHORIZE_URL}?{params}"

    def _token(self, data: dict) -> dict:
        basic = base64.b64encode(f"{settings.zoom_client_id}:{settings.zoom_client_secret}".encode()).decode()
        with self._client() as client:
            response = client.post(_TOKEN_URL, data=data, headers={"Authorization": f"Basic {basic}"})
        if response.is_error:
            raise MeetingPlatformAuthError(f"Zoom refused the sign-in (HTTP {response.status_code}). Connect Zoom again.")
        return response.json()

    def exchange_code_for_token(self, code: str, redirect_uri: str) -> dict:
        return self._token({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri})

    def refresh_access_token(self, refresh_token: str) -> dict:
        # Zoom rotates refresh tokens: the new one in this response replaces the old (tools.py keeps it).
        return self._token({"grant_type": "refresh_token", "refresh_token": refresh_token})

    def fetch_account_email(self, access_token: str) -> str | None:
        with self._client() as client:
            response = client.get(f"{_API}/users/me", headers={"Authorization": f"Bearer {access_token}"})
        return response.json().get("email") if response.is_success else None

    def list_transcripts_batch(self, access_token: str, checkpoint: dict | None, *, now: datetime) -> TranscriptBatch:
        checkpoint = checkpoint or {"from": (now - timedelta(days=LOOKBACK_DAYS)).date().isoformat(),
                                    "to": now.date().isoformat()}
        params = {"from": checkpoint["from"], "to": checkpoint["to"], "page_size": _PAGE_SIZE}
        if checkpoint.get("next_page_token"):
            params["next_page_token"] = checkpoint["next_page_token"]
        headers = {"Authorization": f"Bearer {access_token}"}
        transcripts = []
        with self._client() as client:
            response = client.get(f"{_API}/users/me/recordings", params=params, headers=headers)
            if response.status_code in (401, 403):
                raise MeetingPlatformAuthError("Zoom no longer accepts this connection. Connect Zoom again.")
            response.raise_for_status()
            body = response.json()
            for meeting in body.get("meetings") or []:
                for file in meeting.get("recording_files") or []:
                    if file.get("file_type") != "TRANSCRIPT" or file.get("status", "completed") != "completed":
                        continue
                    if not on_host(file.get("download_url"), "zoom.us"):
                        continue  # never send the person's token anywhere but Zoom
                    download = client.get(file["download_url"], headers=headers)
                    if download.is_error:
                        continue  # picked up again on the next window while it's still recent
                    text = vtt_to_text(download.text)
                    if not text.strip():
                        continue
                    transcripts.append(MeetingTranscript(
                        external_id=f"{meeting.get('uuid') or meeting.get('id')}:{file.get('id')}",
                        title=meeting.get("topic") or "Zoom meeting",
                        occurred_at=_parse_time(meeting.get("start_time")) or now,
                        text=text, attendees=[], source_url=meeting.get("share_url"),
                    ))
        token = body.get("next_page_token")
        return TranscriptBatch(transcripts, {**checkpoint, "next_page_token": token} if token else None)

    def send_chat_message(self, access_token: str, to_email: str, text: str) -> str:
        """Send one Team Chat direct message as the person to a contact, by email. Returns Zoom's message id.
        Raises MessageRefused on a 4xx (not sent); a timeout or 5xx raises httpx errors (delivery unknown)."""
        with self._client() as client:
            response = client.post(f"{_API}/chat/users/me/messages", headers={"Authorization": f"Bearer {access_token}"},
                                   json={"message": text, "to_contact": to_email})
        if response.status_code in (401, 403):
            raise MessageRefused("Zoom didn't allow this message. Connect Zoom again so Ondatrace can send chat messages.")
        if 400 <= response.status_code < 500:
            raise MessageRefused(f"Zoom refused the message (HTTP {response.status_code}). Check that the recipient "
                                 "is one of your Zoom contacts.")
        response.raise_for_status()
        message_id = (response.json() or {}).get("id")
        if not message_id:
            raise ValueError("Zoom did not return a message id.")
        return str(message_id)


    def create_meeting(self, access_token: str, title: str, agenda: str, start: datetime, duration: int, invitees: list[str]) -> dict:
        """Create on the signed-in host's account. Invitations are sent separately through Team Chat."""
        with self._client() as client:
            response = client.post(f"{_API}/users/me/meetings", headers={"Authorization": f"Bearer {access_token}"},
                json={"topic": title, "agenda": agenda, "type": 2, "start_time": start.isoformat(),
                      "duration": duration, "timezone": "UTC",
                      "settings": {"waiting_room": True, "join_before_host": False}})
        if 400 <= response.status_code < 500:
            raise MessageRefused("Zoom refused to schedule this meeting. Check your host account and reconnect with meeting scheduling permission.")
        response.raise_for_status()
        body = response.json()
        if not body.get("id") or not on_host(body.get("join_url"), "zoom.us"):
            raise ValueError("Zoom returned an incomplete meeting receipt.")
        return {"id": str(body["id"]), "join_url": body["join_url"]}
