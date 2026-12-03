"""Salesforce platform OAuth for the read-only Opportunity signal connector.

The browser flow uses Salesforce's authorization-code grant. The resulting refresh token is kept
inside the existing encrypted org_connectors.credentials blob; Opportunity reads remain read-only.
"""
from __future__ import annotations

from urllib.parse import urlencode

import httpx

from pmo_agents.config import settings
from pmo_agents.connectors.errors import ConnectorError


_AUTHORIZE_URL = "https://login.salesforce.com/services/oauth2/authorize"
_TOKEN_URL = "https://login.salesforce.com/services/oauth2/token"
_SCOPES = "api refresh_token"


class SalesforceOAuthClient:
    def __init__(self, *, transport=None):
        self.transport = transport

    @property
    def configured(self) -> bool:
        return bool(settings.salesforce_client_id and settings.salesforce_client_secret)

    def build_authorize_url(self, state: str, redirect_uri: str) -> str:
        if not self.configured:
            raise ConnectorError("Salesforce OAuth is not configured")
        return _AUTHORIZE_URL + "?" + urlencode({
            "response_type": "code",
            "client_id": settings.salesforce_client_id,
            "redirect_uri": redirect_uri,
            "scope": _SCOPES,
            "state": state,
        })

    def _post_token(self, data: dict) -> dict:
        kwargs = {"timeout": 30.0}
        if self.transport is not None:
            kwargs["transport"] = self.transport
        with httpx.Client(**kwargs) as client:
            response = client.post(_TOKEN_URL, data=data, follow_redirects=False)
        if response.is_error or response.is_redirect:
            raise ConnectorError(f"Salesforce OAuth token request failed (HTTP {response.status_code})")
        payload = response.json()
        if not isinstance(payload, dict) or not payload.get("access_token"):
            raise ConnectorError("Salesforce OAuth returned an invalid token response")
        return payload

    def exchange_code_for_token(self, code: str, redirect_uri: str) -> dict:
        return self._post_token({
            "grant_type": "authorization_code",
            "code": code,
            "client_id": settings.salesforce_client_id,
            "client_secret": settings.salesforce_client_secret,
            "redirect_uri": redirect_uri,
        })

    def refresh_access_token(self, refresh_token: str) -> dict:
        return self._post_token({
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": settings.salesforce_client_id,
            "client_secret": settings.salesforce_client_secret,
        })
