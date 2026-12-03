"""Read-only Jira Cloud: a site's projects, and one project's issues as a PPMConnector.

Rebuilt from the read-only Jira sync saved in docs/salvage/codex-jira-sync/ and adapted to the
current connector interface. It signs in with an Atlassian account email and API token (Basic auth,
read-only use), reads one project's issues through the v3 JQL search API, and returns them as
ExternalTasks for connectors.sync.sync_ppm_tasks to upsert.

- A full, bounded snapshot every time (up to 1,000 issues): simpler and safer than incremental JQL,
  which depends on the Jira user's timezone. Upserts key on the issue key, so re-reading updates
  rows instead of duplicating them.
- Status: the issue's own status name, plus Jira's status category (to do / in progress / done)
  as status_category, so a team's custom status ("In Review", "QA") still lands in the right bucket
  when the connector has no explicit mapping for it.
- Any malformed response fails the whole pull, so a partial snapshot is never saved.
- Both kinds of Atlassian API token work (see JiraSite).
- JiraSite also lists a site's projects, for importing a whole site at once (pmo_agents/jira_import.py).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from urllib.parse import quote, urlsplit

import httpx

from pmo_agents.connectors.base import ExternalTask
from pmo_agents.connectors.errors import ConnectorError

_PROJECT_KEY = re.compile(r"[A-Z][A-Z0-9_]{1,29}\Z")
_CLOUD_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
GATEWAY = "https://api.atlassian.com/ex/jira"
_REFUSED = "Jira turned down the sign-in. Check the email, API token (tokens expire after at most a year) and project access."
MAX_ISSUES = 1000
MAX_PROJECTS = 500
_CATEGORY = {"new": "not_started", "indeterminate": "in_progress", "done": "done"}


def validate_jira_site(site_url: str) -> str:
    """https://<team>.atlassian.net, or ValueError with a message for the form. Only Atlassian-hosted
    sites, so the credentials can never be sent to an arbitrary host."""
    site = urlsplit((site_url or "").strip())
    host = (site.hostname or "").lower()
    if (site.scheme != "https" or not host.endswith(".atlassian.net") or host.count(".") != 2
            or not host.split(".")[0] or site.port or site.username or site.password
            or site.path not in ("", "/") or site.query or site.fragment):
        raise ValueError("Enter your Jira Cloud address, like https://your-team.atlassian.net.")
    return f"https://{host}"


def validate_jira_cloud(site_url: str, project_key: str) -> tuple[str, str]:
    """(https://<team>.atlassian.net, PROJECTKEY), or ValueError with a message for the form."""
    site = validate_jira_site(site_url)
    key = (project_key or "").strip().upper()
    if not _PROJECT_KEY.fullmatch(key):
        raise ValueError("Enter the Jira project key, like PLAT (letters, numbers or underscores).")
    return site, key


@dataclass(frozen=True)
class JiraProject:
    key: str
    name: str
    description: str | None
    lead: str | None
    issue_count: int | None
    last_issue_update: datetime | None


class JiraSite:
    """One Jira Cloud site, read with a person's email and API token.

    Both kinds of Atlassian API token work. A classic token is used against the site itself; a token
    "with scopes" (which Atlassian recommends, and which needs the read:jira-work scope) is only
    accepted through Atlassian's API gateway, api.atlassian.com/ex/jira/<cloudId>. So when the site
    turns the token down, the first request looks up the site's cloud id (its public
    /_edge/tenant_info) and retries through the gateway; later requests go straight there."""

    def __init__(
        self, site_url: str, email: str = "", api_token: str = "", transport: httpx.BaseTransport | None = None,
        *, access_token: str | None = None, cloud_id: str | None = None,
    ):
        """Either an email and API token, or (after Atlassian sign-in) an OAuth access token and the
        site's cloud id, which always go through the gateway."""
        self.site_url = validate_jira_site(site_url)
        self.email = (email or "").strip()
        self.api_token = api_token or ""
        self.access_token = access_token
        self._transport = transport  # tests pass an httpx.MockTransport
        self._base: str | None = None  # the address that accepted the token, once known
        if access_token:
            if not isinstance(cloud_id, str) or not _CLOUD_ID.fullmatch(cloud_id):
                raise ConnectorError("This Jira connection is missing its site id. Connect Jira again.")
            self._base = f"{GATEWAY}/{cloud_id}"
        elif "@" not in self.email or not self.api_token:
            raise ConnectorError("A Jira account email and API token are needed.")

    @classmethod
    def from_credentials(cls, site_url: str, credentials: dict, transport: httpx.BaseTransport | None = None) -> "JiraSite":
        if credentials.get("access_token"):
            return cls(site_url, transport=transport, access_token=credentials["access_token"],
                       cloud_id=credentials.get("cloud_id"))
        return cls(site_url, credentials.get("email") or "", credentials.get("api_token") or "", transport)

    def __enter__(self) -> "JiraSite":
        if self.access_token:
            auth, headers = None, {"Accept": "application/json", "Authorization": f"Bearer {self.access_token}"}
        else:
            auth, headers = (self.email, self.api_token), {"Accept": "application/json"}
        self._http = httpx.Client(
            auth=auth, follow_redirects=False, timeout=15.0, headers=headers, transport=self._transport,
        )
        return self

    def __exit__(self, *exc) -> None:
        self._http.close()

    def request(self, method: str, path: str, **kwargs) -> dict:
        """One JSON request to the Jira REST API (path like /rest/api/3/...) that answers with an
        object, with Ondatrace's own messages for the failures a person can act on."""
        payload = self.call(method, path, **kwargs)
        if not isinstance(payload, dict):
            raise ConnectorError("Jira sent a response Ondatrace didn't expect; nothing was saved.")
        return payload

    def call(self, method: str, path: str, **kwargs):
        """Like request, for any JSON answer: an object, a list (user search), or None when Jira
        answers a change with no content (204)."""
        try:
            response = self._send(method, path, **kwargs)
            if response.status_code in (401, 403) and self._base is None:
                gateway = self._gateway_url()
                if gateway is not None:
                    self._base = gateway
                    response = self._send(method, path, **kwargs)
            if response.status_code in (401, 403):
                raise ConnectorError(_REFUSED)
            if self._base is None:
                self._base = self.site_url
            if response.status_code == 404:
                raise ConnectorError("Jira couldn't find that site, project or issue.")
            if response.status_code == 429:
                raise ConnectorError("Jira asked us to slow down. The next sync will try again.")
            if response.status_code == 400:
                raise ConnectorError("Jira refused the change: " + _jira_errors(response))
            response.raise_for_status()
            if response.status_code == 204 or not response.content:
                return None
            return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ConnectorError("Couldn't reach Jira right now. Check the address and try again.") from exc

    def _send(self, method: str, path: str, **kwargs) -> httpx.Response:
        return self._http.request(method, f"{self._base or self.site_url}{path}", **kwargs)

    def _gateway_url(self) -> str | None:
        """The API gateway address for this site, or None if the site's cloud id can't be found. The
        id goes into a URL path, so only a well-formed one is used."""
        try:
            response = self._http.get(f"{self.site_url}/_edge/tenant_info", auth=None)
            cloud_id = response.json().get("cloudId") if response.status_code == 200 else None
        except (httpx.HTTPError, ValueError, AttributeError):
            return None
        if not isinstance(cloud_id, str) or not _CLOUD_ID.fullmatch(cloud_id):
            return None
        return f"{GATEWAY}/{cloud_id}"

    def list_projects(self) -> list[JiraProject]:
        """Every live project the token can browse, with its lead, issue count and last activity."""
        projects: list[JiraProject] = []
        start = 0
        while True:
            payload = self.request("GET", "/rest/api/3/project/search", params={
                "startAt": start, "maxResults": 50, "expand": "description,lead,insight", "orderBy": "name",
            })
            page = payload.get("values")
            if not isinstance(page, list):
                raise ConnectorError("Jira sent a response Ondatrace didn't expect; nothing was saved.")
            for p in page:
                if not isinstance(p, dict) or not isinstance(p.get("key"), str) or not isinstance(p.get("name"), str):
                    raise ConnectorError("Jira sent a project without a key or name; nothing was saved.")
                if p.get("archived") or not _PROJECT_KEY.fullmatch(p["key"]):
                    continue
                insight = p.get("insight") if isinstance(p.get("insight"), dict) else {}
                lead = p.get("lead") if isinstance(p.get("lead"), dict) else {}
                description = p.get("description") if isinstance(p.get("description"), str) else None
                projects.append(JiraProject(
                    key=p["key"], name=p["name"].strip() or p["key"], description=(description or "").strip() or None,
                    lead=lead.get("displayName"), issue_count=_int_or_none(insight.get("totalIssueCount")),
                    last_issue_update=_datetime_or_none(insight.get("lastIssueUpdateTime")),
                ))
            if len(projects) > MAX_PROJECTS:
                raise ConnectorError(f"This Jira site has more than {MAX_PROJECTS} projects, the current limit.")
            if payload.get("isLast") is not False or not page:
                return projects
            start += len(page)

    def search_issues(self, project_key: str) -> list[dict]:
        issues: list[dict] = []
        token = None
        seen_tokens: set[str] = set()
        while True:
            body = {
                "jql": f"project = {project_key} ORDER BY updated ASC",
                "fields": ["summary", "status", "assignee", "duedate"],
                "maxResults": 100,
            }
            if token:
                body["nextPageToken"] = token
            payload = self.request("POST", "/rest/api/3/search/jql", json=body)
            page = payload.get("issues")
            if not isinstance(page, list):
                raise ConnectorError("Jira sent a response Ondatrace didn't expect; nothing was saved.")
            issues.extend(page)
            if len(issues) > MAX_ISSUES:
                raise ConnectorError(f"This Jira project has more than {MAX_ISSUES} issues, the current sync limit.")
            token = payload.get("nextPageToken")
            is_last = payload.get("isLast")
            if ((is_last is not None and not isinstance(is_last, bool))
                    or (token is not None and (not isinstance(token, str) or not token.strip()))):
                raise ConnectorError("Jira's paging stopped unexpectedly; nothing was saved.")
            # An empty page can still have a continuation. Never mistake it, or an explicitly
            # non-final page without a cursor, for a full snapshot: sync would mark unseen tasks
            # missing from Jira. Older responses may omit isLast on the terminal page.
            if is_last is True or (is_last is None and token is None):
                return issues
            if token is None:
                raise ConnectorError("Jira's paging stopped unexpectedly; nothing was saved.")
            if token in seen_tokens or len(seen_tokens) >= 50:
                raise ConnectorError("Jira's paging stopped unexpectedly; nothing was saved.")
            seen_tokens.add(token)


def _jira_errors(response: httpx.Response) -> str:
    """Jira's own explanation of a 400 ("Field 'duedate' cannot be set..."), short enough to show."""
    try:
        body = response.json()
    except ValueError:
        return "it didn't say why."
    messages = list(body.get("errorMessages") or []) + [str(v) for v in (body.get("errors") or {}).values()]
    return ("; ".join(messages) or "it didn't say why.")[:300]


def _int_or_none(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _datetime_or_none(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


class JiraCloudConnector:
    """One Jira project's issues, as the PPMConnector a project's sync reads."""

    # pull_tasks always returns every issue in the project, so an issue missing from it was deleted
    # or moved (connectors/sync.py marks its task missing_from_source_at).
    full_snapshot = True

    def __init__(self, config: dict, credentials: dict, transport: httpx.BaseTransport | None = None):
        self.site_url, self.project_key = validate_jira_cloud(config.get("site_url", ""), config.get("project_key", ""))
        self._site = JiraSite.from_credentials(self.site_url, credentials, transport)

    def _search(self) -> list[dict]:
        with self._site as site:
            return site.search_issues(self.project_key)

    def pull_tasks(self, since: datetime | None) -> list[ExternalTask]:
        try:
            issues = self._search()
        except (httpx.HTTPError, ValueError) as exc:
            raise ConnectorError("Couldn't reach Jira right now. Check the address and try again.") from exc

        tasks: list[ExternalTask] = []
        seen: set[str] = set()
        for issue in issues:
            fields = issue.get("fields") if isinstance(issue, dict) else None
            if not isinstance(fields, dict) or not isinstance(issue.get("key"), str) or not isinstance(fields.get("summary"), str):
                raise ConnectorError("Jira sent an issue without a key or title; nothing was saved.")
            status = fields.get("status") or {}
            assignee = fields.get("assignee") or {}
            if not isinstance(status, dict) or not isinstance(assignee, dict):
                raise ConnectorError("Jira sent issue details Ondatrace didn't expect; nothing was saved.")
            due = fields.get("duedate")
            try:
                due_date = date.fromisoformat(due) if due else None
            except (TypeError, ValueError) as exc:
                raise ConnectorError("Jira sent a due date Ondatrace couldn't read; nothing was saved.") from exc
            if issue["key"] in seen:
                raise ConnectorError("Jira sent the same issue twice; the next sync will try again.")
            seen.add(issue["key"])
            category = ((status.get("statusCategory") or {}) if isinstance(status.get("statusCategory"), dict) else {}).get("key")
            tasks.append(ExternalTask(
                external_id=issue["key"], title=fields["summary"], owner=assignee.get("displayName"),
                owner_email=assignee.get("emailAddress"),
                status=status.get("name") or "Unknown", due_date=due_date,
                status_category=_CATEGORY.get(category),
                source_url=f"{self.site_url}/browse/{quote(issue['key'], safe='')}",
            ))
        return tasks

