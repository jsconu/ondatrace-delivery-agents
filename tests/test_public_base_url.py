"""OAuth callbacks and emailed links use the site's public https address (APP_BASE_URL). Behind
Railway's proxy the request arrives as plain http, and providers reject an http redirect."""

from starlette.requests import Request

from pmo_agents.config import settings
from webapp.deps import public_base_url


def _request() -> Request:
    return Request({"type": "http", "scheme": "http", "server": ("internal", 8080), "path": "/",
                    "root_path": "", "headers": [(b"host", b"ondatrace.example")], "query_string": b""})


def test_the_configured_address_wins(monkeypatch):
    monkeypatch.setattr(settings, "app_base_url", "https://ondatrace.example/")
    assert public_base_url(_request()) == "https://ondatrace.example"


def test_without_one_the_request_address_is_used(monkeypatch):
    monkeypatch.setattr(settings, "app_base_url", None)
    assert public_base_url(_request()) == "http://ondatrace.example"
