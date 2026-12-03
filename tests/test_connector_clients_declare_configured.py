"""Every real connector client says whether this deployment has the provider's app credentials. Connect routes read
client.configured with no fallback, so a client that forgot it fails here instead of sending people to the provider's
"missing client_id" page (the Slack bug of 2026-11-09)."""
import pytest

from pmo_agents.calendar_sync.google_client import GoogleCalendarClient
from pmo_agents.calendar_sync.microsoft_client import MicrosoftCalendarClient
from pmo_agents.connectors.atlassian_oauth import AtlassianOAuthClient
from pmo_agents.connectors.salesforce_oauth import SalesforceOAuthClient
from pmo_agents.connectors.slack_client import RealSlackClient
from pmo_agents.connectors.teams_oauth import TeamsOAuthClient
from pmo_agents.docs_export.google_docs_client import GoogleDocsClient
from pmo_agents.docs_export.word_client import WordDocsClient
from pmo_agents.email_sync.gmail_client import GmailClient
from pmo_agents.email_sync.outlook_client import OutlookClient
from pmo_agents.meeting_platforms.google_meet import GoogleMeetClient
from pmo_agents.meeting_platforms.webex import WebexClient
from pmo_agents.meeting_platforms.zoom import ZoomClient

REAL_CLIENTS = [GoogleCalendarClient, MicrosoftCalendarClient, AtlassianOAuthClient, SalesforceOAuthClient,
                RealSlackClient, TeamsOAuthClient, GoogleDocsClient, WordDocsClient, GmailClient, OutlookClient,
                GoogleMeetClient, WebexClient, ZoomClient]


@pytest.mark.parametrize("client_class", REAL_CLIENTS, ids=lambda c: c.__name__)
def test_each_real_client_declares_configured_itself(client_class):
    assert "configured" in vars(client_class) or any("configured" in vars(base) for base in client_class.__mro__[1:-1]
                                                     if not getattr(base, "_is_protocol", False))
    assert isinstance(client_class().configured, bool)
