"""FastAPI DB dependency -- kept as a thin, overridable indirection specifically so tests can
substitute the same `pg_conn` fixture connection every other test in this project already uses,
instead of the real connection pool. See tests/webapp/conftest.py for the override.
"""

from __future__ import annotations

import uuid
from typing import Iterator

import psycopg
from fastapi import Request
from starlette.concurrency import run_in_threadpool

from pmo_agents.config import settings
from pmo_agents.billing.stripe_client import RealStripeClient, StripeClient
from pmo_agents.calendar_sync.base import CalendarClient
from pmo_agents.calendar_sync.google_client import GoogleCalendarClient
from pmo_agents.calendar_sync.microsoft_client import MicrosoftCalendarClient
from pmo_agents.connectors.slack_client import RealSlackClient, SlackClient
from pmo_agents.connectors.atlassian_oauth import AtlassianOAuthClient
from pmo_agents.connectors.salesforce_oauth import SalesforceOAuthClient
from pmo_agents.connectors.teams_oauth import TeamsOAuthClient
from pmo_agents.db import get_conn
from pmo_agents.docs_export.base import DocsClient
from pmo_agents.docs_export.google_docs_client import GoogleDocsClient
from pmo_agents.docs_export.word_client import WordDocsClient
from pmo_agents.email_sync.base import EmailClient
from pmo_agents.email_sync.gmail_client import GmailClient
from pmo_agents.email_sync.outlook_client import OutlookClient
from pmo_agents.llm_client import LLMClient
from pmo_agents.llm_router import default_client
from pmo_agents.llm_usage import RecordingLLMClient
from pmo_agents.merch.pod_client import PrintfulClient, PrintOnDemandClient
from pmo_agents.notifications.email import EmailSender, default_email_sender
from pmo_agents.pdf_export.renderer import PDFRenderer, Xhtml2PdfRenderer
from pmo_agents.voice.stt_client import DeepgramClient, SpeechToTextClient
from pmo_agents.voice.tts_client import ElevenLabsClient, TextToSpeechClient


_COMMIT_BEFORE_RESPONSE = "db_conn_to_commit"


def get_db(request: Request) -> Iterator[psycopg.Connection]:
    """Production dependency: delegates to pmo_agents.db.get_conn's pooled connection, commits on
    clean exit / rolls back and re-raises on exception -- mirrors every CLI's own
    `with get_conn() as conn: ... conn.commit()` block.

    FastAPI only finishes this dependency after the response has gone out, so a form's redirect
    could reach the browser, and the next page load, before the commit. CommitBeforeResponse
    commits the connection as the response starts; the commit here is then a no-op."""
    with get_conn() as conn:
        setattr(request.state, _COMMIT_BEFORE_RESPONSE, conn)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            # Never left behind for a connection that's going back to the pool.
            request.scope["state"].pop(_COMMIT_BEFORE_RESPONSE, None)


class CommitBeforeResponse:
    """ASGI middleware: commits the request's database connection (get_db) just before the response
    starts, so whatever the browser loads next sees this request's changes. Must be the innermost
    middleware, so it runs inside the request's own task while get_db still holds the connection.
    An endpoint that raised has already rolled back and dropped the connection, so its error
    response commits nothing."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        state = scope.setdefault("state", {})

        async def send_after_commit(message):
            if message["type"] == "http.response.start":
                conn = state.pop(_COMMIT_BEFORE_RESPONSE, None)
                if conn is not None:
                    await run_in_threadpool(conn.commit)
            await send(message)

        await self.app(scope, receive, send_after_commit)


def get_llm_client(request: Request) -> LLMClient:
    """Real Claude API client by default. Exists as an overridable dependency (mirroring get_db)
    specifically so tests can substitute FakeLLMClient through app.dependency_overrides -- Intake's
    run_intake_turn takes llm_client as a plain function argument, not something HTTP-injectable,
    so without this seam the offline test suite would have no way to exercise the real webapp route
    logic without either skipping it or hitting the live API.

    On an org's pages every call is recorded against that org (pmo_agents/llm_usage.py), so the
    operator can see what each org's AI use costs. Check its budget before every actual call,
    including follow-up tool turns. Resolving the dependency alone never blocks manual work.
    Global Help uses the membership-validated navigation org, when one exists."""
    client = default_client()
    org_id = request.path_params.get("org_id")
    if org_id is None:
        org_id = getattr(getattr(request, "state", None), "nav_org_id", None)
    try:
        uuid.UUID(str(org_id))
    except ValueError:
        return client
    return RecordingLLMClient(client, str(org_id), enforce_budget=True)


def get_stripe_client() -> StripeClient:
    """Real Stripe client by default. Exists as an overridable dependency (mirroring get_llm_client)
    specifically so tests can substitute FakeStripeClient through app.dependency_overrides -- the
    offline test suite never calls the real Stripe API, the same way it never calls the real
    Claude API."""
    return RealStripeClient()


def get_stt_client() -> SpeechToTextClient:
    """Real Deepgram client by default (Phase 42) -- overridable so tests substitute FakeSTTClient."""
    return DeepgramClient()


def get_tts_client() -> TextToSpeechClient:
    """Real ElevenLabs client by default (Phase 42) -- overridable so tests substitute FakeTTSClient."""
    return ElevenLabsClient()


def get_email_sender() -> EmailSender:
    """Real SMTP-based sender by default (Phase 47.4) -- overridable so tests substitute
    FakeEmailSender. A future real Gmail/Outlook OAuth integration is a new EmailSender
    implementation swapped in here, with no change to any calling route."""
    return default_email_sender()


def get_pdf_renderer() -> PDFRenderer:
    """Real xhtml2pdf-based renderer by default (Phase 48) -- overridable so tests substitute
    FakePDFRenderer, the same way no webapp test ever calls a real external client directly."""
    return Xhtml2PdfRenderer()


def get_slack_client() -> SlackClient:
    """Real Slack client by default (Phase 50) -- overridable so tests substitute FakeSlackClient."""
    return RealSlackClient()


def get_workspace_accounts():
    """Google Workspace / Microsoft 365 account sign-in; overridable in web tests."""
    from pmo_agents.workspace_accounts import WorkspaceAccounts
    return WorkspaceAccounts()


def get_atlassian_oauth_client() -> AtlassianOAuthClient:
    """Atlassian sign-in for Jira; overridable in web tests so no live Atlassian endpoint is used."""
    return AtlassianOAuthClient()


def get_salesforce_oauth_client() -> SalesforceOAuthClient:
    """Server-side Salesforce OAuth client; overridable in web tests so no live token endpoint is used."""
    return SalesforceOAuthClient()


def get_teams_oauth_client() -> TeamsOAuthClient:
    """Microsoft sign-in for Teams channels; overridable in web tests so no live Microsoft endpoint is used."""
    return TeamsOAuthClient()


def get_pod_client() -> PrintOnDemandClient:
    """Real Printful client by default -- overridable so tests substitute FakePrintOnDemandClient.
    Order submission is a deliberate, admin-triggered action (never automatic), same fail-closed
    instinct as every other real-world-consequence action in this app."""
    return PrintfulClient()


def get_google_calendar_client() -> CalendarClient:
    """Real Google Calendar client by default (Phase 53) -- overridable so tests substitute
    FakeCalendarClient."""
    return GoogleCalendarClient()


def get_microsoft_calendar_client() -> CalendarClient:
    """Real Microsoft/Outlook (Graph) client by default (Phase 53) -- overridable so tests
    substitute FakeCalendarClient."""
    return MicrosoftCalendarClient()


def get_gmail_client() -> EmailClient:
    """Real Gmail client by default (Phase 54) -- overridable so tests substitute FakeEmailClient."""
    return GmailClient()


def get_outlook_client() -> EmailClient:
    """Real Microsoft/Outlook (Graph mail) client by default (Phase 54) -- overridable so tests
    substitute FakeEmailClient."""
    return OutlookClient()


def get_google_docs_client() -> DocsClient:
    """Real Google Docs (Drive API) client by default (Phase 55) -- overridable so tests
    substitute FakeDocsClient."""
    return GoogleDocsClient()


def get_word_docs_client() -> DocsClient:
    """Real Microsoft Word (Graph OneDrive) client by default (Phase 55) -- overridable so tests
    substitute FakeDocsClient."""
    return WordDocsClient()


def get_meeting_platform_clients() -> dict:
    """Zoom, Webex and Google Meet transcript clients by provider -- overridable so tests substitute
    fakes (pmo_agents/meeting_platforms)."""
    from pmo_agents.meeting_platforms.google_meet import GoogleMeetClient
    from pmo_agents.meeting_platforms.webex import WebexClient
    from pmo_agents.meeting_platforms.zoom import ZoomClient
    return {"zoom": ZoomClient(), "webex": WebexClient(), "google_meet": GoogleMeetClient()}


class VoiceNotSetUp(Exception):
    """Voice isn't set up in this version (VOICE_ENABLED is off); main.py shows a plain page."""


def require_voice_enabled() -> None:
    """Every voice page and endpoint is refused while voice is off, so no voice call can be made."""
    from pmo_agents.config import settings
    if not settings.voice_enabled or not settings.server_ai_enabled:
        raise VoiceNotSetUp()


def public_base_url(request: Request) -> str:
    """The site's public address, for links and OAuth callbacks. Behind Railway's proxy the request
    itself arrives as plain http, which providers reject as a redirect, so APP_BASE_URL wins."""
    return (settings.app_base_url or str(request.base_url)).rstrip("/")
