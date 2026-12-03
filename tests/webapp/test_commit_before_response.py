"""A form's redirect must not reach the browser before its changes are committed, or the page the
browser loads next can show the state from before the click."""

from contextlib import contextmanager

from fastapi import Depends, FastAPI
from fastapi.responses import RedirectResponse
from fastapi.testclient import TestClient

from webapp import deps


class _Conn:
    def __init__(self, events):
        self.events = events

    def commit(self):
        self.events.append("commit")

    def rollback(self):
        self.events.append("rollback")


def _app(monkeypatch, events):
    @contextmanager
    def _get_conn():
        try:
            yield _Conn(events)
        finally:
            events.append("returned to pool")

    monkeypatch.setattr(deps, "get_conn", _get_conn)
    app = FastAPI()
    app.add_middleware(deps.CommitBeforeResponse)

    @app.post("/ok")
    def ok(conn=Depends(deps.get_db)):
        return RedirectResponse("/next", status_code=303)

    @app.post("/boom")
    def boom(conn=Depends(deps.get_db)):
        raise RuntimeError("boom")

    async def record_send(scope, receive, send):
        async def _send(message):
            if message["type"] == "http.response.start":
                events.append("response sent")
            await send(message)
        await app_inner(scope, receive, _send)

    app_inner = app.build_middleware_stack()
    return record_send


def test_changes_are_committed_before_the_response_goes_out(monkeypatch):
    events = []
    client = TestClient(_app(monkeypatch, events))
    assert client.post("/ok", follow_redirects=False).status_code == 303
    assert events.index("commit") < events.index("response sent") < events.index("returned to pool")


def test_a_failed_request_rolls_back_and_commits_nothing(monkeypatch):
    events = []
    client = TestClient(_app(monkeypatch, events), raise_server_exceptions=False)
    assert client.post("/boom").status_code == 500
    assert "commit" not in events
    assert events.index("rollback") < events.index("returned to pool")
