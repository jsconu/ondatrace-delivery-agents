"""Connect a whole Google Workspace or Microsoft 365 account in one sign-in.

Mail, calendar and docs used to be three separate connections per provider, each with its own
sign-in. A person now connects their account once: Ondatrace asks the provider for everything it
reads in one consent screen, then saves the existing per-service connections (user_email_connections,
user_calendar_connections, user_docs_connections) from that one sign-in, so every sync and export
keeps working unchanged.

That works because every service uses the provider's one app (settings.google_client_id /
microsoft_client_id; config.py falls each service back to it), and a sign-in is only good with the
app that made it. Google refresh tokens can be reused; Microsoft's stay valid when refreshed, so each
service keeping its own copy is fine for both.

What isn't in it: Teams channel messages and Teams meeting transcripts need permissions only a
Microsoft 365 admin can grant, so asking for them here would stop everyone else signing in. They stay
separate (Sources -> Teams, and Meeting transcripts).
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import httpx

from pmo_agents.calendar_sync import tools as calendar_tools
from pmo_agents.config import settings
from pmo_agents.docs_export import tools as docs_tools
from pmo_agents.email_sync import tools as email_tools


@dataclass(frozen=True)
class Account:
    key: str
    label: str
    services: tuple[tuple[str, str], ...]     # (kind, what it's called there)
    authorize_url: str
    token_url: str
    me_url: str
    scopes: str
    extra_params: tuple[tuple[str, str], ...]


ACCOUNTS = {
    "google": Account(
        "google", "Google Workspace", (("email", "Gmail"), ("calendar", "Google Calendar"), ("docs", "Google Docs")),
        "https://accounts.google.com/o/oauth2/v2/auth", "https://oauth2.googleapis.com/token",
        "https://www.googleapis.com/oauth2/v2/userinfo",
        # The union of what each service asks for on its own (gmail_client, google_client, google_docs_client).
        "https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.send "
        "https://www.googleapis.com/auth/calendar.events https://www.googleapis.com/auth/drive.file email",
        (("access_type", "offline"), ("prompt", "consent"), ("include_granted_scopes", "true")),
    ),
    "microsoft": Account(
        "microsoft", "Microsoft 365", (("email", "Outlook"), ("calendar", "Outlook Calendar"), ("docs", "Word")),
        "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        "https://login.microsoftonline.com/common/oauth2/v2.0/token",
        "https://graph.microsoft.com/v1.0/me",
        # outlook_client, microsoft_client and word_client's scopes together; none needs an admin.
        "offline_access https://graph.microsoft.com/Mail.Read https://graph.microsoft.com/Mail.Send "
        "https://graph.microsoft.com/Calendars.ReadWrite https://graph.microsoft.com/Files.ReadWrite.AppFolder "
        "https://graph.microsoft.com/User.Read",
        (("response_mode", "query"),),
    ),
}

_GMAIL_SCOPES = ("https://www.googleapis.com/auth/gmail.readonly", "https://www.googleapis.com/auth/gmail.send")


def offered(provider: str) -> Account:
    """ACCOUNTS[provider] as it's offered now. While Gmail is paused for the pilot (pilot_scope.py),
    Google's sign-in leaves Gmail out entirely: asking for Gmail at all would need Google's paid
    security assessment, whatever the person meant to connect. Calendar and Docs stay."""
    from pmo_agents.pilot_scope import paused
    account = ACCOUNTS[provider]
    if provider == "google" and paused("gmail"):
        return replace(account, services=tuple(s for s in account.services if s[0] != "email"),
                       scopes=" ".join(s for s in account.scopes.split() if s not in _GMAIL_SCOPES))
    return account


# Gmail's inbox tabs, by their label ids. Primary (CATEGORY_PERSONAL) isn't offered: it is the inbox.
GMAIL_TABS = (("CATEGORY_PROMOTIONS", "Promotions"), ("CATEGORY_SOCIAL", "Social"),
              ("CATEGORY_UPDATES", "Updates"), ("CATEGORY_FORUMS", "Forums"))
_GMAIL_LABELS_URL = "https://gmail.googleapis.com/gmail/v1/users/me/labels"

_STORES = {"email": email_tools, "calendar": calendar_tools, "docs": docs_tools}


class AccountSignInError(Exception):
    """A sign-in that didn't work out; the message is safe to show."""


class WorkspaceAccounts:
    """The provider calls, behind one object so tests can swap in a fake."""

    def __init__(self, transport: httpx.BaseTransport | None = None):
        self.transport = transport

    def configured(self, provider: str) -> bool:
        return bool(getattr(settings, f"{provider}_client_id") and getattr(settings, f"{provider}_client_secret"))

    def build_authorize_url(self, provider: str, state: str, redirect_uri: str) -> str:
        account = offered(provider)
        params = httpx.QueryParams({
            "client_id": getattr(settings, f"{provider}_client_id"), "redirect_uri": redirect_uri,
            "response_type": "code", "scope": account.scopes, "state": state, **dict(account.extra_params),
        })
        return f"{account.authorize_url}?{params}"

    def exchange(self, provider: str, code: str, redirect_uri: str) -> dict:
        with httpx.Client(timeout=30.0, transport=self.transport) as client:
            response = client.post(ACCOUNTS[provider].token_url, data={
                "code": code, "redirect_uri": redirect_uri, "grant_type": "authorization_code",
                "client_id": getattr(settings, f"{provider}_client_id"),
                "client_secret": getattr(settings, f"{provider}_client_secret"),
            })
        if response.is_error:
            raise AccountSignInError(f"{ACCOUNTS[provider].label} turned down the sign-in. Try Connect again.")
        tokens = response.json()
        if not tokens.get("access_token") or not tokens.get("refresh_token"):
            raise AccountSignInError(f"{ACCOUNTS[provider].label} didn't give lasting access. Try Connect again.")
        return tokens

    def account_email(self, provider: str, access_token: str) -> str | None:
        with httpx.Client(timeout=30.0, transport=self.transport) as client:
            response = client.get(ACCOUNTS[provider].me_url, headers={"Authorization": f"Bearer {access_token}"})
        if response.is_error:
            return None
        body = response.json()
        return body.get("email") or body.get("mail") or body.get("userPrincipalName")


    def list_mail_labels(self, provider: str, access_token: str) -> list[dict]:
        """What a person can choose to skip: Gmail's tabs and their own labels; Outlook's "Other" tab.
        Each is {"id", "name", "kind": "tab" | "label"}. A failed read still offers the tabs."""
        if provider == "microsoft":
            return [{"id": "other", "name": "Other", "kind": "tab"}]
        tabs = [{"id": i, "name": n, "kind": "tab"} for i, n in GMAIL_TABS]
        try:
            with httpx.Client(timeout=30.0, transport=self.transport) as client:
                response = client.get(_GMAIL_LABELS_URL, headers={"Authorization": f"Bearer {access_token}"},
                                      follow_redirects=False)
        except httpx.HTTPError:
            return tabs
        if response.is_error or response.is_redirect:
            return tabs
        labels = [
            {"id": label["id"], "name": label["name"], "kind": "label"}
            for label in response.json().get("labels", [])
            if isinstance(label, dict) and label.get("type") == "user" and label.get("id") and label.get("name")
        ]
        return tabs + sorted(labels, key=lambda label: label["name"].casefold())


def connect(conn, user_id: str, provider: str, tokens: dict, account_email: str | None) -> list[str]:
    """Saves the account's mail, calendar and docs connections from one sign-in. Returns what was
    connected, by its name there ("Gmail", "Google Calendar", "Google Docs")."""
    account = offered(provider)
    for kind, _ in account.services:
        _STORES[kind].create_connection(conn, user_id, provider, tokens, account_email)
    return [name for _, name in account.services]


def account_status(conn, user_id: str) -> list[dict]:
    """Per account: whether it's connected, as which address, and which of its services are on."""
    tables = {"email": "user_email_connections", "calendar": "user_calendar_connections", "docs": "user_docs_connections"}
    status = []
    for account in map(offered, ACCOUNTS):
        services, emails = [], set()
        for kind, name in account.services:
            row = conn.execute(
                f"SELECT provider_account_email FROM {tables[kind]} WHERE user_id = %s AND provider = %s",  # noqa: S608
                (user_id, account.key),
            ).fetchone()
            services.append({"kind": kind, "name": name, "connected": row is not None})
            if row and row["provider_account_email"]:
                emails.add(row["provider_account_email"])
        status.append({
            "key": account.key, "label": account.label, "services": services,
            "connected": any(s["connected"] for s in services), "complete": all(s["connected"] for s in services),
            "email": ", ".join(sorted(emails)) or None,
        })
    return status
