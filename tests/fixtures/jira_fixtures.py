"""A fake Jira Cloud site for the site-import tests: an httpx MockTransport that answers the project
list and each project's issue search, and records what was asked."""

from __future__ import annotations

import json

import httpx

SITE = "https://acme.atlassian.net"
CREDS = {"email": "lead@acme.example", "api_token": "tok"}


def jira_project(key, name, issues=3, updated="2026-09-30T10:00:00.000+0000", lead="Ana", archived=False, description=None):
    return {
        "key": key, "name": name, "archived": archived, "description": description,
        "lead": {"displayName": lead}, "insight": {"totalIssueCount": issues, "lastIssueUpdateTime": updated},
    }


def jira_issue(key, summary, status="To Do", category="new", due=None, assignee="Ana"):
    return {"key": key, "fields": {
        "summary": summary, "duedate": due, "assignee": {"displayName": assignee} if assignee else None,
        "status": {"name": status, "statusCategory": {"key": category}},
    }}


class FakeJiraSite:
    def __init__(self, projects, issues_by_key=None, refuse=False):
        self.projects = projects
        self.issues_by_key = issues_by_key or {}
        self.refuse = refuse
        self.requests: list[tuple[str, str]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, str(request.url)))
        if self.refuse:
            return httpx.Response(401)
        if request.url.path.endswith("/rest/api/3/project/search"):
            return httpx.Response(200, json={"values": self.projects, "isLast": True})
        if request.url.path.endswith("/rest/api/3/search/jql"):
            key = json.loads(request.content)["jql"].split()[2]
            if key not in self.issues_by_key:
                return httpx.Response(404)
            return httpx.Response(200, json={"issues": self.issues_by_key[key], "isLast": True})
        return httpx.Response(404)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def use_fake_jira(monkeypatch, fake: FakeJiraSite) -> FakeJiraSite:
    """Points every JiraSite (the import's and each project connector's sync) at the fake site."""
    from pmo_agents.connectors import jira_adapter

    original = jira_adapter.JiraSite.__init__

    def init(self, site_url, email="", api_token="", transport=None, **kwargs):
        original(self, site_url, email, api_token, fake.transport, **kwargs)

    monkeypatch.setattr(jira_adapter.JiraSite, "__init__", init)
    return fake
