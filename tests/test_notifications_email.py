import base64
import json
import smtplib

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from pmo_agents.config import settings
from pmo_agents.notifications import email as email_module
from pmo_agents.notifications.email import (
    GmailApiEmailSender,
    SmtpEmailSender,
    default_email_sender,
)


class _RaisingSMTP:
    def __init__(self, *args, **kwargs):
        raise AssertionError("smtplib.SMTP should never be constructed when smtp_host is unset")


def test_send_is_a_no_op_when_smtp_host_is_unset(monkeypatch):
    monkeypatch.setattr(settings, "smtp_host", None)
    monkeypatch.setattr(smtplib, "SMTP", _RaisingSMTP)
    SmtpEmailSender().send(["a@example.com"], "subject", "body")  # must not raise


def test_send_is_a_no_op_when_there_are_no_recipients(monkeypatch):
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(smtplib, "SMTP", _RaisingSMTP)
    SmtpEmailSender().send([], "subject", "body")  # must not raise


class _FakeSMTP:
    instances: list["_FakeSMTP"] = []

    def __init__(self, host, port, timeout=None):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.started_tls = False
        self.logged_in = None
        self.sent = None
        _FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def starttls(self):
        self.started_tls = True

    def login(self, username, password):
        self.logged_in = (username, password)

    def sendmail(self, from_addr, to_addrs, message):
        self.sent = (from_addr, to_addrs, message)


def test_send_makes_a_real_smtp_call_when_configured(monkeypatch):
    _FakeSMTP.instances = []
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_port", 587)
    monkeypatch.setattr(settings, "smtp_username", "bot@example.com")
    monkeypatch.setattr(settings, "smtp_password", "secret")
    monkeypatch.setattr(settings, "notification_from_email", "notify@example.com")
    monkeypatch.setattr(smtplib, "SMTP", _FakeSMTP)

    SmtpEmailSender().send(["a@example.com", "b@example.com"], "Milestone completed", "It's done.")

    assert len(_FakeSMTP.instances) == 1
    fake = _FakeSMTP.instances[0]
    assert fake.host == "smtp.example.com"
    assert fake.started_tls is True
    assert fake.logged_in == ("bot@example.com", "secret")
    from_addr, to_addrs, message = fake.sent
    assert from_addr == "notify@example.com"
    assert to_addrs == ["a@example.com", "b@example.com"]
    assert "Milestone completed" in message
    assert "It's done." in message


class _UnreachableSMTP:
    def __init__(self, *args, **kwargs):
        raise TimeoutError("timed out")


def test_send_gives_up_with_a_timeout_and_reports_failure(monkeypatch):
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "notification_from_email", "from@example.com")
    monkeypatch.setattr(smtplib, "SMTP", _UnreachableSMTP)
    assert SmtpEmailSender().send(["a@example.com"], "subject", "body") is False


def test_send_passes_a_timeout_and_reports_success(monkeypatch):
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "notification_from_email", "from@example.com")
    _FakeSMTP.instances.clear()
    monkeypatch.setattr(smtplib, "SMTP", _FakeSMTP)
    assert SmtpEmailSender().send(["a@example.com"], "subject", "body") is True
    assert _FakeSMTP.instances[-1].timeout


# ---- Gmail API sender ----------------------------------------------------------------------------

_RSA = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_SERVICE_ACCOUNT = json.dumps({
    "client_email": "mailer@ondatrace-test.iam.gserviceaccount.com",
    "private_key": _RSA.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()).decode(),
    "token_uri": "https://oauth2.googleapis.com/token",
})


def _unb64(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _fake_google(calls: list, send_status: int = 200):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.host == "oauth2.googleapis.com":
            assertion = dict(x.split("=", 1) for x in request.content.decode().split("&"))["assertion"]
            header, claims, signature = assertion.split(".")
            _RSA.public_key().verify(_unb64(signature), f"{header}.{claims}".encode(),
                                     padding.PKCS1v15(), hashes.SHA256())  # raises if the signature is wrong
            payload = json.loads(_unb64(claims))
            assert payload["sub"] == "ondatrace@example.com"
            assert payload["scope"] == "https://www.googleapis.com/auth/gmail.send"
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        assert request.headers["Authorization"] == "Bearer tok"
        return httpx.Response(send_status, json={"id": "1"})
    return httpx.Client(transport=httpx.MockTransport(handler))


def _gmail_settings(monkeypatch):
    email_module._TOKENS.clear()
    monkeypatch.setattr(settings, "gmail_service_account_json", _SERVICE_ACCOUNT)
    monkeypatch.setattr(settings, "notification_from_email", "ondatrace@example.com")


def test_gmail_api_sends_as_the_mailbox_with_a_signed_token(monkeypatch):
    _gmail_settings(monkeypatch)
    calls = []
    sender = GmailApiEmailSender(http=_fake_google(calls))
    assert sender.configured
    assert sender.send(["a@example.com"], "Your code", "It is 123456") is True
    raw = json.loads(calls[-1].content)["raw"]
    message = _unb64(raw).decode()
    assert "To: a@example.com" in message and "Subject: Your code" in message
    assert "From: ondatrace@example.com" in message

    sender.send(["b@example.com"], "Again", "body")  # the token is reused, not requested again
    assert [c.url.host for c in calls].count("oauth2.googleapis.com") == 1


def test_gmail_api_failure_returns_false(monkeypatch):
    _gmail_settings(monkeypatch)
    sender = GmailApiEmailSender(http=_fake_google([], send_status=403))
    assert sender.send(["a@example.com"], "s", "b") is False


def test_default_sender_prefers_gmail_and_falls_back_to_smtp(monkeypatch):
    _gmail_settings(monkeypatch)
    assert isinstance(default_email_sender(), GmailApiEmailSender)
    monkeypatch.setattr(settings, "gmail_service_account_json", "not json")
    assert isinstance(default_email_sender(), SmtpEmailSender)
