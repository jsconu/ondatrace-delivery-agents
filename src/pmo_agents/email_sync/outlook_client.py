"""The only module that talks to Microsoft's own identity/Graph mail APIs. Mirrors
calendar_sync/microsoft_client.py's exact Protocol-based seam.

Confirmed against Microsoft's own identity platform v2.0 auth code flow
(learn.microsoft.com/entra/identity-platform/v2-oauth2-auth-code-flow) and Graph API v1.0 mail
docs (learn.microsoft.com/graph/api/user-list-messages, learn.microsoft.com/graph/api/user-sendmail)
directly (2026-09-08), not from memory -- re-verify if this stops working, since vendor APIs drift.

Uses the /common tenant (any Microsoft/organizational account) and client_secret-based
confidential-web-app auth, no PKCE -- same account-agnostic stance and named, deferred hardening
tradeoff as calendar_sync/microsoft_client.py.

Deliberately a SEPARATE Azure app registration from the calendar one (microsoft_gmail_client_id/
secret, not microsoft_calendar_client_id/secret) -- an Azure app registration's granted delegated
permissions are its own, independently-revocable set; reusing the calendar app's credentials here
would silently grant it mail scopes too.

Two real, confirmed Microsoft-specific differences from Gmail, not equalized artificially:
(1) sendMail returns 202 Accepted with NO response body -- Microsoft sends genuinely never get a
    message id back (send_message returns None here, always -- a real vendor limitation, not a bug).
(2) messages.list returns full message data in paginated batches without per-message follow-up.
    Full bodies and paging were rechecked against Graph v1.0 documentation on 2026-10-01.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from hashlib import sha256
import re
from urllib.parse import unquote, urlsplit

import httpx

from pmo_agents.config import settings
from pmo_agents.connectors.read_http import pages, plain_body, read_page, safe_next
from pmo_agents.email_sync.base import EmailBatch, EmailMessage
from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.email_sync.errors import EmailAuthError, ExpiredEmailCursor

_TENANT = "common"
_AUTHORIZE_URL = f"https://login.microsoftonline.com/{_TENANT}/oauth2/v2.0/authorize"
_TOKEN_URL = f"https://login.microsoftonline.com/{_TENANT}/oauth2/v2.0/token"
_ME_URL = "https://graph.microsoft.com/v1.0/me"
_MESSAGES_URL = "https://graph.microsoft.com/v1.0/me/messages"
_SEND_MAIL_URL = "https://graph.microsoft.com/v1.0/me/sendMail"
_GRAPH_ORIGIN = "https://graph.microsoft.com"
_DELTA_FOLDERS = ("inbox", "sentitems")
_DELTA_PATH_RE = re.compile(
    r"^/v1[.]0/me/mailfolders(?:/[^/]+|[(]'[^']+'[)])/messages/delta$",
    re.IGNORECASE,
)


def _folder_delta_path(folder: str) -> str:
    if folder not in _DELTA_FOLDERS:
        raise ConnectorError("Outlook returned invalid delta folder")
    return f"/v1.0/me/mailFolders/{folder}/messages/delta"


def _folder_delta_url(folder: str) -> str:
    return _GRAPH_ORIGIN + _folder_delta_path(folder)


def _safe_delta_link(url: str, *, expected_path: str | None = None) -> tuple[str, str]:
    """Validate one Graph message-delta cursor and optionally bind it to its known collection path.

    Graph can canonicalize a well-known folder such as inbox/sentitems to an opaque folder id in
    nextLink/deltaLink. The first such path comes directly from the response to our fixed initial
    folder request; after that we persist and require that exact path on every resumed request.
    """
    parsed = urlsplit(url)
    decoded_path = unquote(parsed.path)
    if (
        parsed.scheme != "https"
        or parsed.netloc != "graph.microsoft.com"
        or parsed.username
        or parsed.password
        or parsed.fragment
        or not _DELTA_PATH_RE.fullmatch(parsed.path)
        or "\\" in url
        or ".." in decoded_path.split("/")
        or any(ord(ch) < 32 for ch in url)
        or (expected_path is not None and parsed.path != expected_path)
    ):
        raise ConnectorError("Provider returned an unsafe pagination link")
    return url, parsed.path


def _recipients(item: dict) -> tuple[str, ...]:
    """To and Cc addresses of a Graph message."""
    return tuple(
        r["emailAddress"]["address"] for key in ("toRecipients", "ccRecipients") for r in item.get(key) or []
        if isinstance(r, dict) and isinstance(r.get("emailAddress"), dict) and r["emailAddress"].get("address"))


def _labels(item: dict) -> tuple[str, ...]:
    """Outlook's Focused Inbox sorting ("focused" or "other"), the one thing a person can choose to skip."""
    value = item.get("inferenceClassification")
    return (value,) if value in ("focused", "other") else ()


def _cursor_entry(url: str, path: str) -> dict:
    checked, checked_path = _safe_delta_link(url, expected_path=path)
    return {"url": checked, "path": checked_path}


def _saved_cursor(entry, folder: str) -> dict:
    """Read a persisted cursor. New state binds URL+path; legacy Inbox state used one URL string."""
    if isinstance(entry, dict) and isinstance(entry.get("url"), str) and isinstance(entry.get("path"), str):
        return _cursor_entry(entry["url"], entry["path"])
    if isinstance(entry, str):
        # Only legacy Inbox state ever stored a bare cursor and the old client already restricted it
        # to the well-known Inbox collection.
        expected = _folder_delta_path(folder)
        checked, path = _safe_delta_link(entry, expected_path=expected)
        return {"url": checked, "path": path}
    raise ConnectorError("Outlook returned invalid completed delta state")


# offline_access is required to get a refresh_token at all; Mail.Send/Mail.Read cover both
# directions this integration needs; User.Read covers the /me call for the connected account's email.
_SCOPES = (
    "offline_access https://graph.microsoft.com/Mail.Send "
    "https://graph.microsoft.com/Mail.Read https://graph.microsoft.com/User.Read"
)

_LIST_TOP = 20


class OutlookClient:
    @property
    def configured(self) -> bool:
        """Whether this deployment has the provider's app credentials. Without them, sending someone
        to sign in only shows the provider's own "missing client_id" error page."""
        return bool(settings.microsoft_gmail_client_id and settings.microsoft_gmail_client_secret)

    def build_authorize_url(self, state: str, redirect_uri: str) -> str:
        params = httpx.QueryParams(
            {
                "client_id": settings.microsoft_gmail_client_id,
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "response_mode": "query",
                "scope": _SCOPES,
                "state": state,
            }
        )
        return f"{_AUTHORIZE_URL}?{params}"

    def exchange_code_for_token(self, code: str, redirect_uri: str) -> dict:
        with httpx.Client(timeout=30.0) as client:
            response = client.post(
                _TOKEN_URL,
                data={
                    "client_id": settings.microsoft_gmail_client_id,
                    "client_secret": settings.microsoft_gmail_client_secret,
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                    "scope": _SCOPES,
                },
            )
        response.raise_for_status()
        return response.json()

    def refresh_access_token(self, refresh_token: str) -> dict:
        with httpx.Client(timeout=30.0) as client:
            response = client.post(
                _TOKEN_URL,
                data={
                    "client_id": settings.microsoft_gmail_client_id,
                    "client_secret": settings.microsoft_gmail_client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                    "scope": _SCOPES,
                },
            )
        if response.status_code >= 400:
            raise EmailAuthError(f"Microsoft token refresh failed: {response.text}")
        # Microsoft routinely returns a NEW refresh_token that must replace the old one --
        # tools.py::get_valid_access_token handles this explicitly, same as calendar_sync's own.
        return response.json()

    def fetch_account_email(self, access_token: str) -> str | None:
        headers = {"Authorization": f"Bearer {access_token}"}
        with httpx.Client(timeout=30.0) as client:
            response = client.get(_ME_URL, headers=headers)
        response.raise_for_status()
        data = response.json()
        return data.get("mail") or data.get("userPrincipalName")

    def list_recent_messages(self, access_token: str, since: datetime | None) -> list[EmailMessage]:
        headers = {"Authorization": f"Bearer {access_token}", "Prefer": 'outlook.body-content-type="text"'}
        params = {"$orderby": "receivedDateTime desc", "$top": _LIST_TOP,
                  "$select": "id,subject,sender,body,bodyPreview,receivedDateTime,webLink,inferenceClassification,toRecipients,ccRecipients"}
        if since is not None:
            params["$filter"] = f"receivedDateTime ge {since.strftime('%Y-%m-%dT%H:%M:%SZ')}"
        with httpx.Client(timeout=30.0) as client:
            items = list(pages(client, _MESSAGES_URL, headers, origin="https://graph.microsoft.com",
                               prefix="/v1.0/", params=params))
        return [EmailMessage(
            external_id=item["id"], subject=item.get("subject") or "(no subject)",
            sender=(item.get("sender") or {}).get("emailAddress", {}).get("address"),
            body=plain_body(item.get("body")) if item.get("body") else item.get("bodyPreview") or "",
            occurred_at=datetime.fromisoformat(item["receivedDateTime"].replace("Z", "+00:00")),
            source_url=item.get("webLink"), labels=_labels(item), recipients=_recipients(item),
        ) for item in items if item.get("receivedDateTime")]

    def list_messages_batch(self, access_token, since, checkpoint=None, *, max_pages=5):
        if not 1 <= max_pages <= 100:
            raise ValueError('Email page budget must be between 1 and 100')
        state = deepcopy(checkpoint) if checkpoint else dict(url=_MESSAGES_URL, initial=True, seen=[])
        headers = {'Authorization': f'Bearer {access_token}', 'Prefer': 'outlook.body-content-type="text"'}
        params = {'$orderby': 'receivedDateTime desc', '$top': _LIST_TOP,
                  '$select': 'id,subject,sender,body,bodyPreview,receivedDateTime,webLink,inferenceClassification,toRecipients,ccRecipients'}
        if since is not None:
            params['$filter'] = f"receivedDateTime ge {since.strftime('%Y-%m-%dT%H:%M:%SZ')}"
        messages = []
        with httpx.Client(timeout=30.0) as client:
            for _ in range(max_pages):
                page = read_page(client, state['url'], headers, origin='https://graph.microsoft.com',
                    prefix='/v1.0/me/messages', seen=state['seen'], params=params if state['initial'] else None)
                for item in page.get('value', []):
                    if item.get('receivedDateTime'):
                        messages.append(EmailMessage(
                            external_id=item['id'], subject=item.get('subject') or '(no subject)',
                            sender=(item.get('sender') or {}).get('emailAddress', {}).get('address'),
                            body=plain_body(item.get('body')) if item.get('body') else item.get('bodyPreview') or '',
                            occurred_at=datetime.fromisoformat(item['receivedDateTime'].replace('Z', '+00:00')),
                            source_url=item.get('webLink'), labels=_labels(item), recipients=_recipients(item)))
                next_url = page.get('@odata.nextLink')
                if not next_url:
                    return EmailBatch(messages)
                state['url'] = safe_next(next_url, 'https://graph.microsoft.com', '/v1.0/me/messages')
                state['initial'] = False
        return EmailBatch(messages, state)


    def list_changes_batch(
        self, access_token, since, checkpoint=None, completed_state=None, *, max_pages=5,
    ):
        """Incrementally sync Inbox and Sent Items with one bounded, resumable scan.

        Microsoft message delta is per folder. A completed provider state therefore contains one
        opaque cursor for Inbox and one for Sent Items. We commit that completed state only after
        both folders finish; an interrupted second folder retains the newly completed first-folder
        cursor inside the encrypted checkpoint.

        Existing Inbox-only completed/checkpoint state is upgraded in place: the saved Inbox cursor
        remains authoritative and Sent Items is bootstrapped before the next overall watermark can
        advance. Provider removals never delete Ondatrace evidence.
        """
        if not 1 <= max_pages <= 100:
            raise ValueError("Email page budget must be between 1 and 100")

        def start_folder(folder, baseline, completed):
            saved = baseline.get(folder)
            if saved:
                cursor = _saved_cursor(saved, folder)
                return {
                    "kind": "folder_delta",
                    "folder": folder,
                    "url": cursor["url"],
                    "path": cursor["path"],
                    "initial": False,
                    "seen": [],
                    "baseline": baseline,
                    "completed": completed,
                }
            return {
                "kind": "folder_delta",
                "folder": folder,
                "url": _folder_delta_url(folder),
                "path": _folder_delta_path(folder),
                "initial": True,
                "seen": [],
                "baseline": baseline,
                "completed": completed,
            }

        if checkpoint is not None and checkpoint.get("kind") == "bootstrap":
            state = start_folder("inbox", {}, {})
        elif checkpoint is not None and checkpoint.get("kind") == "delta":
            # Legacy in-progress Inbox scan. Finish it, then bootstrap Sent Items.
            if not isinstance(checkpoint.get("url"), str):
                raise ConnectorError("Outlook returned invalid delta progress")
            url, path = _safe_delta_link(
                checkpoint["url"], expected_path=_folder_delta_path("inbox")
            )
            state = {
                "kind": "folder_delta",
                "folder": "inbox",
                "url": url,
                "path": path,
                "initial": bool(checkpoint.get("initial")),
                "seen": list(checkpoint.get("seen") or []),
                "baseline": {},
                "completed": {},
            }
        elif checkpoint is not None:
            if checkpoint.get("kind") != "folder_delta" or checkpoint.get("folder") not in _DELTA_FOLDERS:
                raise ConnectorError("Outlook returned invalid delta progress")
            required = ("url", "path", "seen", "baseline", "completed")
            if any(key not in checkpoint for key in required):
                raise ConnectorError("Outlook returned invalid delta progress")
            state = deepcopy(checkpoint)
            state["url"], state["path"] = _safe_delta_link(
                state["url"], expected_path=state["path"]
            )
            if not isinstance(state["seen"], list) or not isinstance(state["baseline"], dict) or not isinstance(state["completed"], dict):
                raise ConnectorError("Outlook returned invalid delta progress")
            # Validate saved cursors before any credential-bearing request.
            state["baseline"] = {
                folder: _saved_cursor(entry, folder)
                for folder, entry in state["baseline"].items()
                if folder in _DELTA_FOLDERS
            }
            state["completed"] = {
                folder: _saved_cursor(entry, folder)
                for folder, entry in state["completed"].items()
                if folder in _DELTA_FOLDERS
            }
        elif completed_state is not None:
            if not isinstance(completed_state, dict):
                raise ConnectorError("Outlook returned invalid completed delta state")
            if isinstance(completed_state.get("folders"), dict):
                baseline = {
                    folder: _saved_cursor(completed_state["folders"].get(folder), folder)
                    for folder in _DELTA_FOLDERS
                }
                state = start_folder("inbox", baseline, {})
            else:
                # Pre-Sent-Items state: keep the old Inbox delta cursor and bootstrap only Sent.
                legacy = _saved_cursor(completed_state.get("delta_url"), "inbox")
                baseline = {"inbox": legacy}
                state = start_folder("sentitems", baseline, {"inbox": legacy})
        else:
            state = start_folder("inbox", {}, {})

        headers = {
            "Authorization": f"Bearer {access_token}",
            "Prefer": 'outlook.body-content-type="text"',
        }
        initial_params = {
            "$select": "id,subject,sender,body,bodyPreview,receivedDateTime,sentDateTime,webLink,inferenceClassification,toRecipients,ccRecipients",
            "$top": _LIST_TOP,
            "changeType": "created",
        }
        messages = []
        pages_used = 0

        with httpx.Client(timeout=30.0) as client:
            while pages_used < max_pages:
                folder = state["folder"]
                # Fixed initial URLs are locally constructed. Resumed/provider URLs are bound to the
                # exact canonical collection path first returned for this folder.
                if state["initial"]:
                    url = _folder_delta_url(folder)
                else:
                    url, _ = _safe_delta_link(state["url"], expected_path=state["path"])
                fingerprint = sha256(url.encode()).hexdigest()
                if fingerprint in state["seen"]:
                    raise ConnectorError("Outlook repeated a delta link")
                if len(state["seen"]) >= 10000:
                    raise ConnectorError("Outlook delta scan exceeded 10,000 pages; cursor was not advanced")

                response = client.get(
                    url,
                    headers=headers,
                    params=initial_params if state["initial"] else None,
                    follow_redirects=False,
                )
                pages_used += 1
                if response.status_code == 410:
                    raise ExpiredEmailCursor("Outlook delta cursor expired; full replay required")
                if response.status_code in (400, 404):
                    try:
                        code = (response.json().get("error") or {}).get("code")
                    except ValueError:
                        code = None
                    if str(code or "").casefold() in {
                        "syncstatenotfound", "resyncrequired", "invaliddeltatoken",
                    }:
                        raise ExpiredEmailCursor("Outlook delta cursor expired; full replay required")
                if response.is_error or response.is_redirect:
                    raise ConnectorError(f"Outlook delta read failed (HTTP {response.status_code})")

                page = response.json()
                if not isinstance(page, dict) or not isinstance(page.get("value", []), list):
                    raise ConnectorError("Outlook returned an invalid delta page")
                state["seen"].append(fingerprint)

                for item in page.get("value", []):
                    if not isinstance(item, dict) or item.get("@removed"):
                        continue
                    stamp = (
                        item.get("sentDateTime") if folder == "sentitems" else item.get("receivedDateTime")
                    ) or item.get("receivedDateTime") or item.get("sentDateTime")
                    if not stamp or not item.get("id"):
                        continue
                    messages.append(EmailMessage(
                        external_id=item["id"],
                        subject=item.get("subject") or "(no subject)",
                        sender=(item.get("sender") or {}).get("emailAddress", {}).get("address"),
                        body=plain_body(item.get("body")) if item.get("body") else item.get("bodyPreview") or "",
                        occurred_at=datetime.fromisoformat(stamp.replace("Z", "+00:00")),
                        source_url=item.get("webLink"),
                        labels=_labels(item),
                        recipients=_recipients(item),
                    ))

                next_url = page.get("@odata.nextLink")
                if next_url:
                    # The first provider link may canonicalize the well-known folder to an opaque id.
                    expected = None if state["initial"] else state["path"]
                    state["url"], state["path"] = _safe_delta_link(next_url, expected_path=expected)
                    state["initial"] = False
                    continue

                delta_url = page.get("@odata.deltaLink")
                if not delta_url:
                    raise ConnectorError("Outlook delta page ended without a deltaLink")
                expected = None if state["initial"] else state["path"]
                delta_url, delta_path = _safe_delta_link(delta_url, expected_path=expected)
                state["completed"][folder] = _cursor_entry(delta_url, delta_path)

                index = _DELTA_FOLDERS.index(folder)
                if index == len(_DELTA_FOLDERS) - 1:
                    return EmailBatch(
                        messages,
                        completed_state={
                            "folders": {name: state["completed"][name] for name in _DELTA_FOLDERS},
                        },
                    )

                next_folder = _DELTA_FOLDERS[index + 1]
                state = start_folder(next_folder, state["baseline"], state["completed"])
                if pages_used >= max_pages:
                    return EmailBatch(messages, state)

        return EmailBatch(messages, state)


    def send_message(self, access_token: str, to_address: str, subject: str, body: str) -> str | None:
        headers = {"Authorization": f"Bearer {access_token}"}
        payload = {
            "message": {
                "subject": subject,
                "body": {"contentType": "Text", "content": body},
                "toRecipients": [{"emailAddress": {"address": to_address}}],
            },
            "saveToSentItems": True,
        }
        with httpx.Client(timeout=30.0) as client:
            response = client.post(_SEND_MAIL_URL, headers=headers, json=payload)
        response.raise_for_status()
        # sendMail returns 202 Accepted with no body -- Microsoft never hands back a message id.
        return None
