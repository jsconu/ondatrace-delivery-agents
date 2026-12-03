"""Zoom and Webex send a finding's follow-up as the person's own direct message (mcp_messages)."""
from contextlib import contextmanager
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row

from pmo_agents import mcp_messages as messages
from pmo_agents.config import settings
from pmo_agents.meeting_platforms import tools as platform_tools
from pmo_agents.meeting_platforms.base import MessageRefused
from pmo_agents.meeting_platforms.webex import WebexClient
from pmo_agents.meeting_platforms.zoom import ZoomClient
from scripts.mcp_examples import seed


def _transport(status, body, seen):
    def handler(request):
        seen.append(request)
        return httpx.Response(status, json=body)
    return httpx.MockTransport(handler)


def test_zoom_sends_a_direct_message_to_a_contact_by_email():
    seen = []
    client = ZoomClient(transport=_transport(201, {"id": "zm-1"}, seen))
    assert client.send_chat_message("tok", "owner@example.com", "Can you confirm?") == "zm-1"
    request = seen[0]
    assert str(request.url) == "https://api.zoom.us/v2/chat/users/me/messages"
    assert request.headers["authorization"] == "Bearer tok"
    assert request.read() == b'{"message":"Can you confirm?","to_contact":"owner@example.com"}'


def test_webex_sends_a_direct_message_by_email_and_asks_for_the_write_scope():
    seen = []
    client = WebexClient(transport=_transport(200, {"id": "wx-1"}, seen))
    assert client.send_message("tok", "owner@example.com", "Can you confirm?") == "wx-1"
    assert str(seen[0].url) == "https://webexapis.com/v1/messages"
    assert b'"toPersonEmail":"owner@example.com"' in seen[0].read()
    assert "spark%3Amessages_write" in client.build_authorize_url("s", "https://app.example/cb")


@pytest.mark.parametrize("client_type,method", [(ZoomClient, "send_chat_message"), (WebexClient, "send_message")])
def test_a_4xx_is_a_definite_refusal_and_a_5xx_is_not(client_type, method):
    with pytest.raises(MessageRefused):
        getattr(client_type(transport=_transport(403, {}, [])), method)("tok", "a@example.com", "hi")
    with pytest.raises(httpx.HTTPStatusError):
        getattr(client_type(transport=_transport(502, {}, [])), method)("tok", "a@example.com", "hi")


class _FakeZoom:
    def __init__(self, outcome):
        self.outcome, self.sent = outcome, []

    def refresh_access_token(self, refresh_token):
        return {"access_token": "fresh", "expires_in": 3600}

    def send_chat_message(self, token, to_email, text):
        self.sent.append((token, to_email, text))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


@pytest.mark.parametrize("outcome,status", [("zm-9", "accepted"), (MessageRefused("Connect Zoom again."), "draft"),
                                            (TimeoutError(), "uncertain")])
def test_zoom_follow_up_is_offered_sent_once_and_left_resendable_only_on_refusal(monkeypatch, outcome, status):
    @contextmanager
    def connect():
        with psycopg.connect(settings.test_database_url, row_factory=dict_row) as c:
            yield c
    with connect() as c:
        world = seed(c)
        org, actor = world["org"], world["user"]
        finding = str(c.execute("INSERT INTO portfolio_findings(org_id,finding_type,headline,explanation) "
                                "VALUES(%s,'outcome_follow_up','Check the due date','The dates differ') RETURNING id",
                                (org,)).fetchone()["id"])
        connection = platform_tools.create_connection(c, actor, "zoom", {"access_token": "old", "refresh_token": "r",
                                                                         "expires_in": 3600}, "pm@example.com")
    fake = _FakeZoom(outcome)
    monkeypatch.setattr(messages, "platform_client", lambda provider: fake)
    draft = str(uuid4())
    try:
        with connect() as c:
            offered = [o for o in messages.choices(c, org, actor, finding) if o["id"] == connection]
            assert offered == [{"id": connection, "transport": "zoom", "label": "Zoom message from pm@example.com"}]
            with pytest.raises(ValueError):
                messages.prepare(c, org, actor, finding, connection, "zoom", "owner@example.com", "Date check",
                                 "x" * 1025, str(uuid4()))
            messages.prepare(c, org, actor, finding, connection, "zoom", "owner@example.com", "Date check",
                             "Please verify the date.", draft)
        if status == "draft":
            with pytest.raises(PermissionError, match="Connect Zoom again"):
                messages.send(connect, org, actor, draft)
        else:
            assert messages.send(connect, org, actor, draft)["status"] == status
            assert messages.send(connect, org, actor, draft)["status"] == status
        assert fake.sent == [("old", "owner@example.com", "Please verify the date.")]
        with connect() as c:
            assert c.execute("SELECT status FROM mcp_message_drafts WHERE id=%s", (draft,)).fetchone()["status"] == status
    finally:
        with connect() as c:
            c.execute("DELETE FROM orgs WHERE id=%s", (org,))
            c.execute("DELETE FROM users WHERE id=%s", (actor,))
