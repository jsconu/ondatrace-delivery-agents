"""Kantata OX as read-only evidence: projects, tasks and posts, bounded and resumable."""
from datetime import datetime, timezone

import httpx
import pytest

from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.connectors.kantata import PER_PAGE, KantataSignalConnector, parse_workspace_ids
from pmo_agents.connectors.registry import CONNECTOR_FACTORIES
from pmo_agents.connectors.signal_sync import sync_native_signals
from pmo_agents.connectors.tools import create_org_connector
from pmo_agents.source_access import can_read_messages

SINCE = datetime(2026, 9, 30, tzinfo=timezone.utc)
WS = {"10": {"id": "10", "title": "Acme rollout"}, "20": {"id": "20", "title": "Beta Corp rollout"}}
USERS = {"users": {"7": {"id": "7", "full_name": "Sam Rivera"}}}


def _page(key, rows, *, extra=None, full=False):
    data = {"count": len(rows), "results": [{"key": key, "id": r["id"]} for r in rows],
            key: {r["id"]: r for r in rows}}
    if full:  # pad results so the adapter asks for the next page
        data["results"] += [{"key": "other", "id": str(i)} for i in range(PER_PAGE - len(rows))]
    data.update(extra or {})
    return data


def _workspace(i, **kw):
    return {"id": str(i), "title": WS.get(str(i), {}).get("title", f"Project {i}"),
            "status": {"message": "On Track"}, "start_date": "2026-09-01", "due_date": "2026-11-15",
            "percentage_complete": 40, "updated_at": "2026-10-01T10:00:00Z", **kw}


def _story(i, ws="10", **kw):
    return {"id": str(i), "title": f"Go-live {i}", "story_type": "milestone", "state": "started",
            "workspace_id": ws, "due_date": "2026-11-01", "assignee_ids": ["7"],
            "updated_at": "2026-10-01T11:00:00Z", **kw}


def _post(i, ws="10", **kw):
    return {"id": str(i), "message": "Client pushed UAT by two weeks.", "workspace_id": ws, "user_id": "7",
            "updated_at": "2026-10-01T12:00:00Z", **kw}


def _adapter(handle, **config):
    return KantataSignalConnector(config, {"access_token": "tok"}, transport=httpx.MockTransport(handle))


def _routes(pages):
    """{phase: [page 1, page 2, ...]} -> a handler, and the (phase, page, params) of each call."""
    calls = []

    def handle(request):
        assert request.method == "GET" and request.url.host == "api.mavenlink.com"
        assert request.headers["authorization"] == "Bearer tok"
        phase = request.url.path.rsplit("/", 1)[-1].removesuffix(".json")
        page = int(request.url.params["page"])
        calls.append((phase, page, dict(request.url.params)))
        return httpx.Response(200, json=pages[phase][page - 1])
    return handle, calls


def test_reads_projects_tasks_and_posts_as_linked_evidence():
    handle, calls = _routes({
        "workspaces": [_page("workspaces", [_workspace(10)])],
        "stories": [_page("stories", [_story(1)], extra={"workspaces": WS, **USERS})],
        "posts": [_page("posts", [_post(5)], extra={"workspaces": WS, **USERS})],
    })
    batch = _adapter(handle).pull_comms_batch(SINCE)

    assert batch.checkpoint is None and [c[0] for c in calls] == ["workspaces", "stories", "posts"]
    assert all(c[2]["order"] == "updated_at:asc" and c[2]["updated_after"] == "2026-09-29T23:55:00+00:00"
               for c in calls)
    project, milestone, post = batch.messages
    assert "Kantata project: Acme rollout" in project.body and "Status: On Track" in project.body
    assert "Due date: 2026-11-15" in project.body
    assert "Kantata milestone: Go-live 1" in milestone.body and "Project: Acme rollout" in milestone.body
    assert "Assigned to: Sam Rivera" in milestone.body and "Due date: 2026-11-01" in milestone.body
    assert post.author == "Sam Rivera" and "Client pushed UAT" in post.body
    assert {m.source_url for m in batch.messages} == {"https://app.mavenlink.com/workspaces/10"}
    assert [m.external_id for m in batch.messages] == [
        "workspaces:10@2026-10-01T10:00:00Z", "stories:1@2026-10-01T11:00:00Z", "posts:5@2026-10-01T12:00:00Z"]


def test_first_read_takes_recent_posts_only_and_skips_archived_projects():
    handle, calls = _routes({p: [_page(p, [])] for p in ("workspaces", "stories", "posts")})
    _adapter(handle).pull_comms_batch(None)
    params = {phase: p for phase, _, p in calls}
    assert "updated_after" not in params["workspaces"] and "updated_after" not in params["stories"]
    assert "include_archived" not in params["workspaces"]
    first_posts = datetime.fromisoformat(params["posts"]["updated_after"])
    assert 89 <= (datetime.now(timezone.utc) - first_posts).days <= 90


def test_a_long_scan_stops_within_its_budget_and_resumes():
    handle, calls = _routes({
        "workspaces": [_page("workspaces", [_workspace(10)])],
        "stories": [_page("stories", [_story(i) for i in range(3)], extra={"workspaces": WS}, full=True),
                    _page("stories", [_story(9)], extra={"workspaces": WS})],
        "posts": [_page("posts", [])],
    })
    source = _adapter(handle)
    first = source.pull_comms_batch(SINCE, max_pages=2)
    assert first.checkpoint == {"phase": 1, "page": 2, "requests": 2} and len(first.messages) == 4
    rest = source.pull_comms_batch(SINCE, first.checkpoint, max_pages=5)
    assert rest.checkpoint is None and [m.external_id.split("@")[0] for m in rest.messages] == ["stories:9"]
    assert [(c[0], c[1]) for c in calls] == [("workspaces", 1), ("stories", 1), ("stories", 2), ("posts", 1)]


def test_chosen_projects_limit_every_kind_of_evidence():
    handle, calls = _routes({
        "workspaces": [_page("workspaces", [_workspace(10)])],
        "stories": [_page("stories", [_story(1, ws="10"), _story(2, ws="20")], extra={"workspaces": WS})],
        "posts": [_page("posts", [_post(5, ws="20")], extra={"workspaces": WS})],
    })
    batch = _adapter(handle, workspace_ids=[10]).pull_comms_batch(SINCE)
    assert calls[0][2]["only"] == "10"
    assert [m.external_id.split("@")[0] for m in batch.messages] == ["workspaces:10", "stories:1"]


@pytest.mark.parametrize("status", [401, 403, 429, 500, 302])
def test_provider_errors_fail_the_read(status):
    source = _adapter(lambda request: httpx.Response(status, json={"errors": ["no"]}))
    with pytest.raises(ConnectorError):
        source.pull_comms_batch(SINCE)


@pytest.mark.parametrize("payload", [
    [], {"count": 1}, {"results": "x"},
    {"results": [{"key": "workspaces", "id": "1"}], "workspaces": {}},
    {"results": [{"key": "workspaces", "id": "1"}], "workspaces": {"1": {"id": "1"}}},
])
def test_malformed_pages_save_nothing(payload):
    with pytest.raises(ConnectorError):
        _adapter(lambda request: httpx.Response(200, json=payload)).pull_comms_batch(SINCE)


@pytest.mark.parametrize("checkpoint", [
    {"phase": 3, "page": 1, "requests": 0}, {"phase": 0, "page": 0, "requests": 0}, {"phase": "0"}, ["x"],
])
def test_invalid_progress_never_calls_kantata(checkpoint):
    def handle(request):
        raise AssertionError("must not call Kantata")
    with pytest.raises(ConnectorError):
        _adapter(handle).pull_comms_batch(SINCE, checkpoint)


def test_settings_are_validated():
    with pytest.raises(ConnectorError):
        KantataSignalConnector({}, {"access_token": " "})
    with pytest.raises(ConnectorError):
        KantataSignalConnector({"workspace_ids": ["10"]}, {"access_token": "t"})
    assert parse_workspace_ids(" 10, 20;10 ,") == [10, 20]
    with pytest.raises(ValueError):
        parse_workspace_ids("10, abc")


def test_kantata_evidence_is_personal_to_whoever_connected_it(pg_conn, org_id, member_id, monkeypatch):
    handle, _ = _routes({
        "workspaces": [_page("workspaces", [_workspace(10)])],
        "stories": [_page("stories", [])], "posts": [_page("posts", [])],
    })
    monkeypatch.setitem(CONNECTOR_FACTORIES, "kantata_signal",
                        lambda config, credentials: KantataSignalConnector(
                            config, credentials, transport=httpx.MockTransport(handle)))
    cid = create_org_connector(pg_conn, org_id, None, "kantata_signal", "signal",
                               config={"owner_user_id": member_id, "workspace_ids": []},
                               credentials={"access_token": "tok"})
    assert sync_native_signals(pg_conn, org_id, cid)["messages_created"] == 1
    assert sync_native_signals(pg_conn, org_id, cid, SINCE)["messages_skipped_duplicate"] == 1
    mid = str(pg_conn.execute("SELECT id FROM inbox_messages WHERE external_source = %s", (cid,)).fetchone()["id"])
    assert can_read_messages(pg_conn, org_id, member_id, [mid])
    assert not can_read_messages(pg_conn, org_id, "another-person", [mid])
