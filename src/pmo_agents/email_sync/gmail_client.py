"""The only module that talks to Gmail's own OAuth/API. Mirrors calendar_sync/google_client.py's
exact Protocol-based seam: everything downstream (the OAuth routes, email_sync/tools.py) depends
only on the EmailClient protocol, so tests substitute a fake without ever making a real HTTP call.

Confirmed against Google's own OAuth 2.0 (developers.google.com/identity/protocols/oauth2/
web-server) and Gmail API v1 (developers.google.com/gmail/api/reference/rest) docs directly
(2026-09-08), not from memory -- re-verify if this stops working, since vendor APIs can drift.

Reuses the IDENTICAL Google OAuth/token/userinfo endpoints calendar_sync/google_client.py already
uses (Google's OAuth is provider-account-level, not API-specific) -- only the scope string differs.
Deliberately uses a SEPARATE OAuth app (google_gmail_client_id/secret, not
google_calendar_client_id/secret): a real Google Cloud OAuth client is scoped to the APIs/scopes it
requests, so reusing the calendar app's credentials here would silently grant it mail scopes too,
conflating two independently-revocable registrations.

Two real, confirmed Gmail-specific quirks:
(1) sending requires a base64url-encoded RFC 2822 message under {"raw": ...} -- built here via
    the stdlib email.mime.text.MIMEText, never a hand-assembled string.
(2) listing needs TWO calls per message: `messages.list` returns only {id, threadId} pairs, so a
    separate `messages.get?format=full` per id is needed to read Subject/From/body -- a real N+1
    cost. Production ingestion counts list, profile, history and detail reads within 25 requests
    per invocation, unlike Microsoft Graph's single-call list.

Gmail history and expiration contracts were checked against Google's own sync, users.history.list
and users.getProfile documentation on 2026-10-01. Only history-list HTTP 404 triggers recovery.
"""

from __future__ import annotations

from email.utils import getaddresses

import base64
from copy import deepcopy
from datetime import datetime, timezone
from email.mime.text import MIMEText
from hashlib import sha256
from urllib.parse import quote

import httpx

from pmo_agents.config import settings
from pmo_agents.connectors.read_http import plain_body
from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.email_sync.base import EmailBatch, EmailMessage
from pmo_agents.email_sync.errors import EmailAuthError, ExpiredEmailCursor

_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN_URL = "https://oauth2.googleapis.com/token"
_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"
_MESSAGES_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
_PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
_HISTORY_URL = "https://gmail.googleapis.com/gmail/v1/users/me/history"

# gmail.send + gmail.readonly cover both directions this integration needs; email is requested
# alongside them so fetch_account_email can show which real account got connected.
_SCOPES = (
    "https://www.googleapis.com/auth/gmail.send "
    "https://www.googleapis.com/auth/gmail.readonly email"
)

_LIST_MAX_RESULTS = 20


class GmailClient:
    @property
    def configured(self) -> bool:
        """Whether this deployment has the provider's app credentials. Without them, sending someone
        to sign in only shows the provider's own "missing client_id" error page."""
        return bool(settings.google_gmail_client_id and settings.google_gmail_client_secret)

    def build_authorize_url(self, state: str, redirect_uri: str) -> str:
        params = httpx.QueryParams(
            {
                "client_id": settings.google_gmail_client_id,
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
                    "client_id": settings.google_gmail_client_id,
                    "client_secret": settings.google_gmail_client_secret,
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
                    "client_id": settings.google_gmail_client_id,
                    "client_secret": settings.google_gmail_client_secret,
                    "grant_type": "refresh_token",
                },
            )
        if response.status_code >= 400:
            raise EmailAuthError(f"Gmail token refresh failed: {response.text}")
        # Google's own refresh response typically omits refresh_token (the original stays valid) --
        # tools.py::get_valid_access_token keeps the existing one on file when this key is absent.
        return response.json()

    def fetch_account_email(self, access_token: str) -> str | None:
        headers = {"Authorization": f"Bearer {access_token}"}
        with httpx.Client(timeout=30.0) as client:
            response = client.get(_USERINFO_URL, headers=headers)
        response.raise_for_status()
        return response.json().get("email")

    def list_recent_messages(self, access_token: str, since: datetime | None) -> list[EmailMessage]:
        headers = {"Authorization": f"Bearer {access_token}"}
        params: dict = {"maxResults": _LIST_MAX_RESULTS}
        if since is not None:
            params["q"] = f"after:{int(since.timestamp())}"
        with httpx.Client(timeout=30.0) as client:
            ids, seen = [], set()
            for _ in range(100):
                list_response = client.get(_MESSAGES_URL, headers=headers, params=params)
                list_response.raise_for_status()
                page = list_response.json()
                ids.extend(item["id"] for item in page.get("messages", []))
                token = page.get("nextPageToken")
                if not token:
                    break
                if token in seen:
                    raise ConnectorError("Gmail repeated a page token")
                seen.add(token)
                params["pageToken"] = token
            else:
                raise ConnectorError("Gmail pagination limit reached; cursor was not advanced")
            ids = list(dict.fromkeys(ids))

            messages = []
            for message_id in ids:
                detail_response = client.get(
                    f"{_MESSAGES_URL}/{message_id}", headers=headers, params={"format": "full"},
                )
                detail_response.raise_for_status()
                messages.append(_parse_message(detail_response.json()))
        return messages

    def list_messages_batch(self, access_token, since, checkpoint=None, *, max_requests=25):
        """Count detail reads as well as list pages; resume even halfway through a page."""
        if not 1 <= max_requests <= 100:
            raise ValueError('Email request budget must be between 1 and 100')
        state = deepcopy(checkpoint) if checkpoint else dict(pending=[], token=None, initial=True, seen=[])
        headers = {'Authorization': f'Bearer {access_token}'}
        messages = []
        with httpx.Client(timeout=30.0) as client:
            for _ in range(max_requests):
                if state['pending']:
                    mid = state['pending'][0]
                    message = _read_message(client, headers, mid)
                    if message is not None:
                        messages.append(message)
                    state['pending'].pop(0)
                elif state['initial'] or state['token']:
                    fingerprint = sha256(str(state['token']).encode()).hexdigest()
                    if fingerprint in state['seen']:
                        raise ConnectorError('Gmail repeated a page token')
                    if len(state['seen']) >= 10000:
                        raise ConnectorError('Gmail scan exceeded 10,000 pages; cursor was not advanced')
                    params = {'maxResults': _LIST_MAX_RESULTS}
                    if since is not None:
                        params['q'] = f'after:{int(since.timestamp())}'
                    if state['token']:
                        params['pageToken'] = state['token']
                    response = client.get(_MESSAGES_URL, headers=headers, params=params, follow_redirects=False)
                    if response.is_error or response.is_redirect:
                        raise ConnectorError(f'Gmail page read failed (HTTP {response.status_code})')
                    page = response.json()
                    state['seen'].append(fingerprint)
                    state['pending'] = list(dict.fromkeys(item['id'] for item in page.get('messages', [])))
                    state['token'] = page.get('nextPageToken')
                    state['initial'] = False
                if not state['pending'] and not state['token'] and not state['initial']:
                    return EmailBatch(messages)
        return EmailBatch(messages, state)

    def list_changes_batch(self, access_token, since, checkpoint=None, completed_state=None, *, max_requests=25):
        """Bootstrap once, then read additions by history ID, including old-dated arrivals.

        Capture the mailbox history before the full scan so concurrent arrivals remain in the
        next incremental scan. Incomplete scans never return a completed history cursor.
        """
        if not 1 <= max_requests <= 100:
            raise ValueError('Email request budget must be between 1 and 100')
        if checkpoint is not None and 'kind' not in checkpoint:
            # Finish migration-085 paging unchanged; the following scan captures a baseline.
            return self.list_messages_batch(access_token, since, checkpoint, max_requests=max_requests)
        state = deepcopy(checkpoint) if checkpoint else None
        headers = {'Authorization': f'Bearer {access_token}'}
        if state is None and completed_state is not None:
            history_id = _history_id(completed_state.get('history_id'))
            state = dict(kind='history', start_history_id=history_id, latest_history_id=history_id,
                         pending=[], token=None, initial=True, seen=[])
        if state is None or state['kind'] == 'bootstrap':
            with httpx.Client(timeout=30.0) as client:
                response = client.get(_PROFILE_URL, headers=headers, follow_redirects=False)
            _check_read(response, 'profile')
            state = dict(kind='full', history_id=_history_id(response.json().get('historyId')), paging=None)
            max_requests -= 1
            if max_requests == 0:
                return EmailBatch([], state)
        if state['kind'] == 'full':
            history_id = _history_id(state['history_id'])
            # A history expiration requires full replay, not a received-date filter: messages
            # added recently may carry old internal dates. Existing evidence deduplicates.
            batch = self.list_messages_batch(access_token, None, state['paging'], max_requests=max_requests)
            if batch.checkpoint is None:
                return EmailBatch(batch.messages, completed_state=dict(history_id=history_id))
            state['paging'] = batch.checkpoint
            return EmailBatch(batch.messages, state)
        if state['kind'] != 'history':
            raise ConnectorError('Gmail returned invalid scan progress')
        _history_id(state['start_history_id'])
        _history_id(state['latest_history_id'])
        messages = []
        with httpx.Client(timeout=30.0) as client:
            for _ in range(max_requests):
                if state['pending']:
                    message = _read_message(client, headers, state['pending'][0])
                    if message is not None:
                        messages.append(message)
                    state['pending'].pop(0)
                elif state['initial'] or state['token']:
                    fingerprint = sha256(str(state['token']).encode()).hexdigest()
                    if fingerprint in state['seen']:
                        raise ConnectorError('Gmail repeated a history page token')
                    if len(state['seen']) >= 10000:
                        raise ConnectorError('Gmail history scan exceeded 10,000 pages; cursor was not advanced')
                    params = dict(maxResults=_LIST_MAX_RESULTS, startHistoryId=state['start_history_id'],
                                  historyTypes='messageAdded')
                    if state['token']:
                        params['pageToken'] = state['token']
                    response = client.get(_HISTORY_URL, headers=headers, params=params, follow_redirects=False)
                    if response.status_code == 404:
                        raise ExpiredEmailCursor('Gmail history expired; full replay required')
                    _check_read(response, 'history')
                    page = response.json()
                    state['latest_history_id'] = _history_id(page.get('historyId'))
                    # The generic messages field duplicates specific changes; only additions
                    # are evidence here. Label/deletion events cannot resolve earlier findings.
                    state['pending'] = list(dict.fromkeys(
                        added['message']['id'] for entry in page.get('history', [])
                        for added in entry.get('messagesAdded', [])))
                    state['seen'].append(fingerprint)
                    state['token'] = page.get('nextPageToken')
                    state['initial'] = False
                if not state['pending'] and not state['token'] and not state['initial']:
                    return EmailBatch(messages, completed_state=dict(history_id=state['latest_history_id']))
        return EmailBatch(messages, state)

    def send_message(self, access_token: str, to_address: str, subject: str, body: str) -> str | None:
        mime_message = MIMEText(body)
        mime_message["to"] = to_address
        mime_message["subject"] = subject
        raw = base64.urlsafe_b64encode(mime_message.as_bytes()).decode("ascii")

        headers = {"Authorization": f"Bearer {access_token}"}
        with httpx.Client(timeout=30.0) as client:
            response = client.post(f"{_MESSAGES_URL}/send", headers=headers, json={"raw": raw})
        response.raise_for_status()
        return response.json().get("id")


def _check_read(response, kind):
    if response.is_error or response.is_redirect:
        raise ConnectorError(f'Gmail {kind} read failed (HTTP {response.status_code})')


def _history_id(value):
    if not isinstance(value, str) or not value or len(value) > 64 or any(c < '0' or c > '9' for c in value):
        raise ConnectorError('Gmail returned an invalid history ID')
    return value


def _read_message(client, headers, message_id):
    # Opaque path segments never become credential-bearing provider-supplied URLs.
    if not isinstance(message_id, str) or not message_id or message_id in ('.', '..'):
        raise ConnectorError('Gmail returned an invalid message ID')
    response = client.get(f'{_MESSAGES_URL}/{quote(message_id, safe="")}', headers=headers,
                          params={'format': 'full'}, follow_redirects=False)
    if response.status_code == 404:
        # Disappearance never deletes historical evidence or resolves an inferred finding.
        return None
    _check_read(response, 'message')
    return _parse_message(response.json())


def _parse_message(data: dict) -> EmailMessage:
    payload = data.get("payload", {})
    headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
    subject = headers.get("subject", "(no subject)")
    sender = headers.get("from")

    body = _extract_body(payload)

    internal_date_ms = int(data.get("internalDate", "0"))
    occurred_at = datetime.fromtimestamp(internal_date_ms / 1000, tz=timezone.utc)

    return EmailMessage(
        external_id=data["id"], subject=subject, sender=sender, body=body, occurred_at=occurred_at,
        labels=tuple(label for label in data.get("labelIds") or () if isinstance(label, str)),
        recipients=tuple(a for _, a in getaddresses([headers.get("to", ""), headers.get("cc", "")]) if "@" in a),
    )


def _extract_body(payload: dict) -> str:
    candidates = []
    def collect(part):
        # Attachments are not message body, even when they contain plain text.
        if part.get('filename'):
            return
        raw = part.get('body', {}).get('data')
        mime = part.get('mimeType', 'text/plain')
        if raw and mime in ('text/plain', 'text/html'):
            candidates.append((mime, _decode_body(raw)))
        for child in part.get('parts') or []:
            collect(child)
    collect(payload)
    plain = [body for mime, body in candidates if mime == 'text/plain']
    if plain:
        return '\n'.join(plain)
    return '\n'.join(plain_body({'contentType': 'html', 'content': body}) for _, body in candidates)


def _decode_body(data: str) -> str:
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")
