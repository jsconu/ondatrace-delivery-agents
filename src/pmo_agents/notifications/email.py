"""Outbound notification email (Phase 47.4) -- a swappable EmailSender Protocol, mirroring
LLMClient/StripeClient/RealStripeClient's own Protocol-then-real-then-fake shape, rather than a
hardcoded smtplib call baked directly into agent code. This is a deliberate forward-compatibility
decision: a future real Gmail/Outlook OAuth inbox integration (reading + sending, not just
outbound notifications) becomes one new class implementing this same Protocol -- callers
(orchestrator_agent/agent.py, digest/agent.py) never need to change.
"""

from __future__ import annotations

import base64
import json
import logging
import smtplib
import time
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Protocol

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from pmo_agents.config import settings

log = logging.getLogger(__name__)

# A mail server that doesn't answer (blocked port, wrong host) must fail fast, not hang the request.
SMTP_TIMEOUT_SECONDS = 15


def _message(body: str, html: str | None):
    """Plain text, or plain text plus an HTML version when one is given (mail apps show the HTML)."""
    if html is None:
        return MIMEText(body)
    message = MIMEMultipart("alternative")
    message.attach(MIMEText(body, "plain", "utf-8"))
    message.attach(MIMEText(html, "html", "utf-8"))
    return message


class EmailSender(Protocol):
    @property
    def configured(self) -> bool: ...
    def send(self, to_addresses: list[str], subject: str, body: str, html: str | None = None) -> bool | None: ...


class SmtpEmailSender:
    """Stdlib smtplib + email.mime.text only -- no new dependency, matching this codebase's own
    stdlib-first bias (PBKDF2 password hashing chose the same way). A no-op, not an error, when
    settings.smtp_host is unset -- mirrors how an absent Deepgram/ElevenLabs/Stripe key degrades
    the feature quietly rather than crashing. THIS is the class a future real Gmail/Outlook OAuth
    integration replaces (a new class implementing the same EmailSender Protocol) -- nothing else
    in this module or its callers changes when that happens.
    """

    @property
    def configured(self) -> bool:
        return bool(settings.smtp_host and (settings.notification_from_email or settings.smtp_username))

    def send(self, to_addresses: list[str], subject: str, body: str, html: str | None = None) -> bool:
        """True once the mail server accepted the message. Ordinary notifications are optional and
        must never break a digest/project cycle, so a failure is logged and returns False rather
        than raising; a caller that tells a person "we emailed you" checks the result."""
        if not self.configured or not to_addresses:
            return False

        message = _message(body, html)
        message["Subject"] = subject
        message["From"] = settings.notification_from_email or settings.smtp_username
        message["To"] = ", ".join(to_addresses)

        try:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=SMTP_TIMEOUT_SECONDS) as server:
                server.starttls()
                if settings.smtp_username and settings.smtp_password:
                    server.login(settings.smtp_username, settings.smtp_password)
                server.sendmail(message["From"], to_addresses, message.as_string())
        except (OSError, smtplib.SMTPException) as exc:
            # The exception type only: never the addresses, subject or body.
            log.warning("Email not sent: %s", type(exc).__name__)
            return False
        return True


# ---- Gmail API -----------------------------------------------------------------------------------

GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
_TOKENS: dict[tuple[str, str], tuple[str, float]] = {}  # (service account, sender) -> (token, expiry)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


class GmailApiEmailSender:
    """Sends as settings.notification_from_email through the Gmail API over HTTPS, for hosts that
    block mail ports. A Google service account (settings.gmail_service_account_json) signs a token
    request as that mailbox, which a Workspace admin allows by domain-wide delegation for the
    gmail.send scope only. Same contract as SmtpEmailSender: False, never an exception, on failure."""

    def __init__(self, http: httpx.Client | None = None):
        self._http = http

    def _key(self) -> dict | None:
        try:
            key = json.loads(settings.gmail_service_account_json or "")
        except ValueError:
            return None
        if not isinstance(key, dict) or not all(key.get(k) for k in ("client_email", "private_key")):
            return None
        return key

    @property
    def configured(self) -> bool:
        return bool(settings.notification_from_email and self._key())

    def _client(self) -> httpx.Client:
        return self._http or httpx.Client(timeout=SMTP_TIMEOUT_SECONDS)

    def _access_token(self, client: httpx.Client, key: dict, sender: str) -> str:
        cache_key = (key["client_email"], sender)
        cached = _TOKENS.get(cache_key)
        if cached and cached[1] > time.time() + 60:
            return cached[0]
        token_uri = key.get("token_uri") or "https://oauth2.googleapis.com/token"
        now = int(time.time())
        header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
        claims = _b64url(json.dumps({
            "iss": key["client_email"], "sub": sender, "scope": GMAIL_SEND_SCOPE,
            "aud": token_uri, "iat": now, "exp": now + 3600,
        }).encode())
        signing_input = f"{header}.{claims}".encode()
        private_key = serialization.load_pem_private_key(key["private_key"].encode(), password=None)
        signature = _b64url(private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256()))
        response = client.post(token_uri, data={
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": f"{header}.{claims}.{signature}",
        })
        response.raise_for_status()
        body = response.json()
        _TOKENS[cache_key] = (body["access_token"], time.time() + float(body.get("expires_in", 3600)))
        return body["access_token"]

    def send(self, to_addresses: list[str], subject: str, body: str, html: str | None = None) -> bool:
        key = self._key()
        sender = settings.notification_from_email
        if not key or not sender or not to_addresses:
            return False
        message = _message(body, html)
        message["Subject"] = subject
        message["From"] = sender
        message["To"] = ", ".join(to_addresses)
        client = self._client()
        try:
            token = self._access_token(client, key, sender)
            response = client.post(
                GMAIL_SEND_URL, json={"raw": _b64url(message.as_bytes())},
                headers={"Authorization": f"Bearer {token}"},
            )
            response.raise_for_status()
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            # The exception type and HTTP status only: never the addresses, subject, body or key.
            status = getattr(getattr(exc, "response", None), "status_code", "")
            log.warning("Email not sent through the Gmail API: %s %s", type(exc).__name__, status)
            return False
        finally:
            if self._http is None:
                client.close()
        return True


def default_email_sender() -> EmailSender:
    """The Gmail API when it's set up, otherwise SMTP (a no-op when that isn't set up either)."""
    gmail = GmailApiEmailSender()
    return gmail if gmail.configured else SmtpEmailSender()
