"""Jira as a write_back WriteTarget: changes to an issue that a person approved in Ondatrace.

It works through the approver's own Atlassian sign-in (connector type jira_cloud_user, made by
"Connect your Jira account" with write scopes), so Jira's history shows them as the editor and Jira's
permissions decide what they may change. Values are in Ondatrace's terms on both sides -- a due date
as YYYY-MM-DD, a status as Ondatrace's status (not_started / in_progress / blocked / done / cancelled),
an owner as the person's display name -- so write_back's "is it still what was approved against"
check compares like with like.

- due_date and title (summary) are plain field edits.
- status goes through the issue's workflow: Jira only allows moving an issue along a transition, and
  each project's workflow differs, so the transition is chosen by where it leads (its status
  category, or a status named like Blocked / Cancelled). No such transition means Jira can't make that
  move for this issue, and the person is told so.
- owner is matched to exactly one assignable Jira user by display name.
- Every change leaves a comment on the issue saying what changed, who approved it and why.

Planned start dates aren't writable: Jira has no standard start-date field (it's a per-site custom
field), so those changes stay in Ondatrace only.

Contracts checked 2026-10-06 against Atlassian's published v3 spec: PUT /issue/{key} and POST
/issue/{key}/transitions and /comment need write:jira-work; /user/assignable/search needs
read:jira-user; /mypermissions needs read:jira-work.
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.connectors.jira_adapter import JiraSite

ISSUE_KEY = re.compile(r"[A-Z][A-Z0-9_]{1,29}-[1-9][0-9]{0,9}\Z")
FIELDS = frozenset({"due_date", "status", "owner", "title"})
# What each Ondatrace field needs Jira to allow, as Jira permission keys.
FIELD_PERMISSIONS = {
    "due_date": "EDIT_ISSUES", "title": "EDIT_ISSUES", "status": "TRANSITION_ISSUES", "owner": "ASSIGN_ISSUES",
}
_CATEGORY_TO_STATUS = {"new": "not_started", "indeterminate": "in_progress", "done": "done"}
_STATUS_TO_CATEGORY = {"not_started": "new", "in_progress": "indeterminate", "done": "done"}
_NAMED = {"blocked": ("blocked", "on hold", "impeded"), "cancelled": ("cancelled", "canceled", "won't do", "wont do", "rejected")}


def _status_of(status: dict) -> str:
    """A Jira status in Ondatrace's terms: a name like Blocked or Cancelled wins, else its category."""
    name = (status.get("name") or "").strip().lower()
    for ours, names in _NAMED.items():
        if name in names:
            return ours
    return _CATEGORY_TO_STATUS.get(((status.get("statusCategory") or {}).get("key")), "in_progress")


def _adf(text: str) -> dict:
    """Plain text as the Atlassian Document Format Jira's v3 comments take."""
    return {"type": "doc", "version": 1, "content": [
        {"type": "paragraph", "content": [{"type": "text", "text": line}]} for line in text.split("\n") if line
    ]}


class JiraWriteTarget:
    tool = "jira"
    tool_label = "Jira"
    writable_fields = {"issue": FIELDS}

    def __init__(self, config: dict, credentials: dict, transport: httpx.BaseTransport | None = None):
        self.site = JiraSite.from_credentials(config.get("site_url", ""), credentials, transport)

    def parse_record(self, external_id: str) -> tuple[str, str] | None:
        return ("issue", external_id) if ISSUE_KEY.fullmatch(external_id or "") else None

    def _issue(self, key: str) -> dict:
        with self.site as site:
            return site.request("GET", f"/rest/api/3/issue/{key}", params={"fields": "summary,duedate,status,assignee"})

    def read_field(self, kind: str, record_id: str, field: str) -> Any:
        fields = self._issue(record_id).get("fields") or {}
        if field == "due_date":
            return fields.get("duedate")
        if field == "title":
            return fields.get("summary")
        if field == "status":
            return _status_of(fields.get("status") or {})
        if field == "owner":
            return (fields.get("assignee") or {}).get("displayName")
        raise ConnectorError(f"Ondatrace can't read {field} from Jira.")

    def write_field(self, kind: str, record_id: str, field: str, value: Any) -> None:
        with self.site as site:
            if field == "due_date":
                site.call("PUT", f"/rest/api/3/issue/{record_id}", json={"fields": {"duedate": value or None}})
            elif field == "title":
                site.call("PUT", f"/rest/api/3/issue/{record_id}", json={"fields": {"summary": value}})
            elif field == "status":
                site.call("POST", f"/rest/api/3/issue/{record_id}/transitions",
                          json={"transition": {"id": self._transition_to(site, record_id, value)}})
            elif field == "owner":
                site.call("PUT", f"/rest/api/3/issue/{record_id}/assignee",
                          json={"accountId": self._account_for(site, record_id, value) if value else None})
            else:
                raise ConnectorError(f"Ondatrace can't change {field} in Jira.")

    def _transition_to(self, site: JiraSite, key: str, status: str) -> str:
        transitions = (site.request("GET", f"/rest/api/3/issue/{key}/transitions").get("transitions") or [])
        named = _NAMED.get(status, ())
        for t in transitions:  # a status named for it first ("Blocked"), then any of the right category
            if (t.get("to") or {}).get("name", "").strip().lower() in named:
                return str(t["id"])
        category = _STATUS_TO_CATEGORY.get(status)
        for t in transitions:
            if category and ((t.get("to") or {}).get("statusCategory") or {}).get("key") == category:
                return str(t["id"])
        raise ConnectorError(f"This issue's Jira workflow has no step to {status.replace('_', ' ')} from where it is now.")

    def _account_for(self, site: JiraSite, key: str, name: str) -> str:
        users = site.call("GET", "/rest/api/3/user/assignable/search", params={"issueKey": key, "query": name}) or []
        exact = [u for u in users if isinstance(u, dict) and (u.get("displayName") or "").strip().lower() == name.strip().lower()]
        if len(exact) != 1:
            raise ConnectorError(f"Couldn't find exactly one person called {name} who can be assigned this issue in Jira.")
        return exact[0]["accountId"]

    def add_note(self, kind: str, record_id: str, text: str) -> None:
        with self.site as site:
            site.call("POST", f"/rest/api/3/issue/{record_id}/comment", json={"body": _adf(text)})

    def allowed_fields(self, kind: str, record_id: str) -> frozenset[str]:
        """The fields this person's Jira account may change on the issue (empty when they can only view)."""
        wanted = sorted(set(FIELD_PERMISSIONS.values()))
        with self.site as site:
            perms = (site.request("GET", "/rest/api/3/mypermissions",
                                  params={"issueKey": record_id, "permissions": ",".join(wanted)}).get("permissions") or {})
        have = {k for k, v in perms.items() if isinstance(v, dict) and v.get("havePermission")}
        return frozenset(f for f, p in FIELD_PERMISSIONS.items() if p in have)
