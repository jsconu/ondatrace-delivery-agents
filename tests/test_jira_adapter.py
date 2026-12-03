import json

import httpx
import pytest

from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.connectors.jira_adapter import JiraCloudConnector, validate_jira_cloud

CONFIG = {"site_url": "https://acme.atlassian.net", "project_key": "plat"}
CREDS = {"email": "lead@acme.example", "api_token": "tok"}


def _issue(key, summary, status, category, due=None, assignee="Ana"):
    return {"key": key, "fields": {
        "summary": summary, "duedate": due, "assignee": {"displayName": assignee} if assignee else None,
        "status": {"name": status, "statusCategory": {"key": category}},
    }}


def _connector(pages, seen=None):
    def handler(request):
        body = json.loads(request.content)
        if seen is not None:
            seen.append((str(request.url), body, request.headers.get("authorization")))
        return httpx.Response(200, json=pages[len(seen) - 1 if seen is not None else 0])
    return JiraCloudConnector(CONFIG, CREDS, transport=httpx.MockTransport(handler))


def test_only_atlassian_cloud_sites_are_accepted():
    assert validate_jira_cloud("https://acme.atlassian.net/", "plat") == ("https://acme.atlassian.net", "PLAT")
    for bad in ("http://acme.atlassian.net", "https://evil.example", "https://acme.atlassian.net.evil.com",
                "https://acme.atlassian.net/path", "https://user@acme.atlassian.net"):
        with pytest.raises(ValueError):
            validate_jira_cloud(bad, "PLAT")


def test_pages_through_issues_and_maps_status_groups():
    seen = []
    pages = [
        {"issues": [_issue("PLAT-1", "Login", "In Review", "indeterminate", due="2026-10-20")], "isLast": False, "nextPageToken": "p2"},
        {"issues": [_issue("PLAT-2", "SSO", "Done", "done", assignee=None), _issue("PLAT-3", "Docs", "To Do", "new")], "isLast": True},
    ]
    tasks = _connector(pages, seen).pull_tasks(None)
    assert [(t.external_id, t.status, t.status_category) for t in tasks] == [
        ("PLAT-1", "In Review", "in_progress"), ("PLAT-2", "Done", "done"), ("PLAT-3", "To Do", "not_started"),
    ]
    assert str(tasks[0].due_date) == "2026-10-20" and tasks[1].owner is None
    assert seen[0][0] == "https://acme.atlassian.net/rest/api/3/search/jql"
    assert seen[0][1]["jql"] == "project = PLAT ORDER BY updated ASC" and seen[1][1]["nextPageToken"] == "p2"
    assert seen[0][2].startswith("Basic ")


def test_a_rejected_token_says_so():
    connector = JiraCloudConnector(CONFIG, CREDS, transport=httpx.MockTransport(lambda r: httpx.Response(401)))
    with pytest.raises(ConnectorError, match="turned down the sign-in"):
        connector.pull_tasks(None)


def test_a_malformed_issue_saves_nothing():
    with pytest.raises(ConnectorError, match="nothing was saved"):
        _connector([{"issues": [{"key": "PLAT-1", "fields": {"status": {}}}], "isLast": True}]).pull_tasks(None)


def test_a_last_page_with_no_next_token_ends_the_sync():
    """Jira leaves nextPageToken null on the last page; isLast may be missing."""
    seen = []
    tasks = _connector([{"issues": [_issue("PLAT-1", "Login", "To Do", "new")], "nextPageToken": None}], seen).pull_tasks(None)
    assert [t.external_id for t in tasks] == ["PLAT-1"] and len(seen) == 1


def test_a_repeated_page_token_saves_nothing():
    pages = [{"issues": [_issue(f"PLAT-{n}", "x", "To Do", "new")], "isLast": False, "nextPageToken": "same"} for n in (1, 2, 3)]
    with pytest.raises(ConnectorError, match="paging stopped"):
        _connector(pages, []).pull_tasks(None)


@pytest.mark.parametrize("tail", [
    {"isLast": False},
    {"isLast": False, "nextPageToken": None},
    {"isLast": False, "nextPageToken": ""},
    {"isLast": "false", "nextPageToken": None},
    {"isLast": False, "nextPageToken": 123},
])
def test_incomplete_or_malformed_paging_never_returns_a_snapshot(tail):
    # Returning PLAT-1 here would let sync mark every other stored Jira task missing.
    pages = [{"issues": [_issue("PLAT-1", "Login", "To Do", "new")], **tail}]
    with pytest.raises(ConnectorError, match="paging stopped"):
        _connector(pages, []).pull_tasks(None)


def test_an_empty_intermediate_page_does_not_end_the_snapshot():
    seen = []
    pages = [
        {"issues": [_issue("PLAT-1", "Login", "To Do", "new")], "isLast": False, "nextPageToken": "p2"},
        {"issues": [], "isLast": False, "nextPageToken": "p3"},
        {"issues": [_issue("PLAT-2", "SSO", "Done", "done")], "isLast": True},
    ]
    tasks = _connector(pages, seen).pull_tasks(None)
    assert [t.external_id for t in tasks] == ["PLAT-1", "PLAT-2"]
    assert len(seen) == 3


def test_an_empty_complete_snapshot_is_still_valid():
    assert _connector([{"issues": [], "isLast": True}]).pull_tasks(None) == []


def test_a_repeated_token_on_an_empty_page_is_rejected():
    pages = [
        {"issues": [_issue("PLAT-1", "Login", "To Do", "new")], "isLast": False, "nextPageToken": "same"},
        {"issues": [], "isLast": False, "nextPageToken": "same"},
    ]
    with pytest.raises(ConnectorError, match="paging stopped"):
        _connector(pages, []).pull_tasks(None)


CLOUD_ID = "1324a887-45db-1bf4-1e99-ef0ff456d421"


def _site_refuses_gateway_works(log, cloud_id=CLOUD_ID):
    def handler(request):
        url = str(request.url)
        log.append((request.method, url, request.headers.get("authorization")))
        if url == "https://acme.atlassian.net/_edge/tenant_info":
            return httpx.Response(200, json={"cloudId": cloud_id})
        if url.startswith("https://api.atlassian.com/ex/jira/"):
            return httpx.Response(200, json={"issues": [_issue("PLAT-1", "Login", "To Do", "new")], "isLast": True})
        return httpx.Response(401)
    return JiraCloudConnector(CONFIG, CREDS, transport=httpx.MockTransport(handler))


def test_a_token_with_scopes_is_used_through_atlassians_gateway():
    """Atlassian recommends scoped tokens, which the site itself turns down."""
    log = []
    tasks = _site_refuses_gateway_works(log).pull_tasks(None)

    assert [t.external_id for t in tasks] == ["PLAT-1"]
    assert tasks[0].source_url == "https://acme.atlassian.net/browse/PLAT-1"   # links still go to the site
    assert [u for _, u, _ in log] == [
        "https://acme.atlassian.net/rest/api/3/search/jql",
        "https://acme.atlassian.net/_edge/tenant_info",
        f"https://api.atlassian.com/ex/jira/{CLOUD_ID}/rest/api/3/search/jql",
    ]
    assert log[1][2] is None                                   # the public lookup gets no credentials


def test_a_malformed_cloud_id_is_never_put_in_a_url():
    log = []
    with pytest.raises(ConnectorError, match="turned down the sign-in"):
        _site_refuses_gateway_works(log, cloud_id="../../evil").pull_tasks(None)
    assert not any("api.atlassian.com" in u for _, u, _ in log)


def test_refused_by_both_the_site_and_the_gateway_says_so():
    def handler(request):
        if str(request.url).endswith("/_edge/tenant_info"):
            return httpx.Response(200, json={"cloudId": CLOUD_ID})
        return httpx.Response(401)
    connector = JiraCloudConnector(CONFIG, CREDS, transport=httpx.MockTransport(handler))
    with pytest.raises(ConnectorError, match="expire after at most a year"):
        connector.pull_tasks(None)
