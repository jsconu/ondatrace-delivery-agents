"""Proves the real CSRF mechanism (webapp/csrf.py) end to end -- every OTHER webapp test in this
suite runs with CSRF protection disabled (tests/conftest.py's own autouse fixture), since updating
~90 forms' worth of existing test call sites for a security property they don't need to prove
would be pure busywork. This file deliberately re-enables the real flag and drives real GET-then-
POST round trips through a real double-submit-cookie check, using /theme (no auth required) as a
simple, safe POST target.
"""

from __future__ import annotations

import pytest

from pmo_agents.config import settings
from webapp.csrf import CSRF_COOKIE_NAME


@pytest.fixture(autouse=True)
def _enable_csrf_protection(monkeypatch):
    monkeypatch.setattr(settings, "csrf_protection_enabled", True)


def test_get_request_sets_a_csrf_cookie(anon_client):
    resp = anon_client.get("/login")
    assert CSRF_COOKIE_NAME in resp.cookies


def test_get_request_renders_csrf_token_into_a_post_form(anon_client):
    resp = anon_client.get("/login")
    token = resp.cookies.get(CSRF_COOKIE_NAME)
    assert token
    assert f'name="csrf_token" value="{token}"' in resp.text


def test_post_with_no_csrf_token_is_rejected(anon_client):
    anon_client.get("/login")  # establishes a real cookie first
    resp = anon_client.post("/theme", data={"theme": "dark"})
    assert resp.status_code == 403


def test_post_with_mismatched_csrf_token_is_rejected(anon_client):
    anon_client.get("/login")
    resp = anon_client.post("/theme", data={"theme": "dark", "csrf_token": "not-the-real-token"})
    assert resp.status_code == 403


def test_post_with_matching_csrf_token_succeeds(anon_client):
    get_resp = anon_client.get("/login")
    token = get_resp.cookies.get(CSRF_COOKIE_NAME)
    resp = anon_client.post("/theme", data={"theme": "dark", "csrf_token": token})
    assert resp.status_code == 303


def test_stripe_webhook_path_is_exempt_from_csrf_check(anon_client):
    # No cookie, no csrf_token field at all -- a real signed-webhook caller has no cookie jar.
    # A valid-shaped, unhandled-event-type payload gets a plain 200 "ok" from the route itself
    # (FakeStripeClient trusts its caller and never raises -- see its own docstring) -- any status
    # OTHER than 403 proves the request reached the route rather than being blocked by CSRF first.
    resp = anon_client.post(
        "/webhooks/stripe",
        content=b'{"id": "evt_test_1", "type": "some.unhandled.type", "data": {"object": {}}}',
        headers={"content-type": "application/json"},
    )
    assert resp.status_code == 200
