"""Google Meet: transcripts of the meetings a person organized or joined.

Built from Google's Meet REST API documentation (2026-10-12), not yet tried against a real account.
Meet writes a transcript when someone turns transcription on (Workspace editions that include it). We
list the person's conference records since the window start (GET /v2/conferenceRecords, filtered by
start time), read each record's transcripts' entries and its participants (for speaker names), and join
them into "Name: words" lines.

Only meetings.space.readonly is needed, which Google classes as sensitive: the app needs Google's free
verification, not the paid security assessment that restricted scopes (drive.readonly, which reading the
transcript Doc would need) require. Transcript entries are kept by Google for 30 days, well beyond our
window. App setup (the Google Cloud project behind GOOGLE_CLIENT_ID, or its own GOOGLE_MEET_CLIENT_ID):
enable the Google Meet REST API, add the scope to the consent screen, add redirect URI
<site>/oauth/meetings/google_meet/callback. See docs/meeting_transcripts_setup.md.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import httpx

from pmo_agents.config import settings
from pmo_agents.meeting_platforms.base import (
    LOOKBACK_DAYS, MeetingPlatformAuthError, MeetingTranscript, TranscriptBatch,
)

_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN_URL = "https://oauth2.googleapis.com/token"
_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"
_API = "https://meet.googleapis.com/v2"
_SCOPES = "https://www.googleapis.com/auth/meetings.space.readonly email"
_RECORDS_PER_BATCH = 10
_MAX_ENTRY_PAGES = 20
_TIMEOUT = 30.0


def _client_id() -> str | None:
    return settings.google_meet_client_id or settings.google_client_id


def _client_secret() -> str | None:
    return settings.google_meet_client_secret or settings.google_client_secret


def _parse_time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def _display_name(participant: dict) -> str | None:
    for kind in ("signedinUser", "anonymousUser", "phoneUser"):
        name = (participant.get(kind) or {}).get("displayName")
        if name:
            return name
    return None


def _lines(entries: list[dict], names: dict[str, str]) -> str:
    """Entries to "Name: words" lines, merging consecutive entries from the same speaker."""
    lines: list[tuple[str, str]] = []
    for entry in entries:
        speaker, words = names.get(entry.get("participant") or "", "Someone"), (entry.get("text") or "").strip()
        if not words:
            continue
        if lines and lines[-1][0] == speaker:
            lines[-1] = (speaker, f"{lines[-1][1]} {words}")
        else:
            lines.append((speaker, words))
    return "\n".join(f"{speaker}: {words}" for speaker, words in lines)


class GoogleMeetClient:
    def __init__(self, transport: httpx.BaseTransport | None = None):
        self.transport = transport

    @property
    def configured(self) -> bool:
        return bool(_client_id() and _client_secret())

    def _client(self) -> httpx.Client:
        return httpx.Client(timeout=_TIMEOUT, transport=self.transport)

    def build_authorize_url(self, state: str, redirect_uri: str) -> str:
        params = httpx.QueryParams({"client_id": _client_id(), "redirect_uri": redirect_uri, "response_type": "code",
                                    "scope": _SCOPES, "access_type": "offline", "prompt": "consent",
                                    "include_granted_scopes": "true", "state": state})
        return f"{_AUTHORIZE_URL}?{params}"

    def _token(self, data: dict) -> dict:
        with self._client() as client:
            response = client.post(_TOKEN_URL, data={**data, "client_id": _client_id(), "client_secret": _client_secret()})
        if response.is_error:
            raise MeetingPlatformAuthError(
                f"Google refused the sign-in (HTTP {response.status_code}). Connect Google Meet again.")
        return response.json()

    def exchange_code_for_token(self, code: str, redirect_uri: str) -> dict:
        return self._token({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri})

    def refresh_access_token(self, refresh_token: str) -> dict:
        return self._token({"grant_type": "refresh_token", "refresh_token": refresh_token})

    def fetch_account_email(self, access_token: str) -> str | None:
        with self._client() as client:
            response = client.get(_USERINFO_URL, headers={"Authorization": f"Bearer {access_token}"})
        return response.json().get("email") if response.is_success else None

    def _get(self, client: httpx.Client, path: str, headers: dict, params: dict | None = None) -> dict:
        response = client.get(f"{_API}/{path}", params=params, headers=headers)
        if response.status_code in (401, 403):
            raise MeetingPlatformAuthError("Google no longer accepts this connection. Connect Google Meet again.")
        response.raise_for_status()
        return response.json()

    def _paged(self, client, path: str, key: str, headers: dict, max_pages: int) -> list[dict]:
        items, token = [], None
        for _ in range(max_pages):
            body = self._get(client, path, headers, {"pageSize": 100, **({"pageToken": token} if token else {})})
            items += body.get(key) or []
            token = body.get("nextPageToken")
            if not token:
                break
        return items

    def list_transcripts_batch(self, access_token: str, checkpoint: dict | None, *, now: datetime) -> TranscriptBatch:
        headers = {"Authorization": f"Bearer {access_token}"}
        since = (checkpoint or {}).get("since") or (now - timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
        params = {"filter": f'start_time>="{since}"', "pageSize": _RECORDS_PER_BATCH}
        if checkpoint and checkpoint.get("page_token"):
            params["pageToken"] = checkpoint["page_token"]
        transcripts = []
        with self._client() as client:
            body = self._get(client, "conferenceRecords", headers, params)
            for record in body.get("conferenceRecords") or []:
                name = record.get("name") or ""
                if not name.startswith("conferenceRecords/") or not record.get("endTime"):
                    continue  # still running; read once it has ended
                found = self._get(client, f"{name}/transcripts", headers).get("transcripts") or []
                ready = [t for t in found if t.get("state") in ("ENDED", "FILE_GENERATED")]
                if not ready:
                    continue
                people = self._paged(client, f"{name}/participants", "participants", headers, 5)
                names = {p.get("name"): _display_name(p) or "Someone" for p in people}
                for transcript in ready:
                    if not str(transcript.get("name", "")).startswith(f"{name}/transcripts/") or ".." in transcript["name"]:
                        continue  # only ever follow names under this record
                    entries = self._paged(client, f"{transcript['name']}/entries", "transcriptEntries", headers,
                                          _MAX_ENTRY_PAGES)
                    text = _lines(entries, names)
                    if not text:
                        continue
                    started = _parse_time(record.get("startTime")) or now
                    transcripts.append(MeetingTranscript(
                        external_id=transcript["name"],
                        title=f"Google Meet, {started:%b %d %H:%M} UTC",
                        occurred_at=started, text=text,
                        attendees=[{"name": n} for n in sorted({n for n in names.values() if n != "Someone"})],
                        source_url=None,
                    ))
        token = body.get("nextPageToken")
        return TranscriptBatch(transcripts, {"since": since, "page_token": token} if token else None)
