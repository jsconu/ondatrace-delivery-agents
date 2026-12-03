"""Proves the real rate-limiting mechanism (webapp/rate_limit.py) end to end -- every OTHER
webapp test in this suite runs with it disabled (tests/conftest.py's own autouse fixture), since
TestClient reports one fixed "testclient" IP for every request in the whole pytest process. This
file deliberately re-enables the real flag and points its independent connection
(_rate_limit_conn) at the shared, rolled-back pg_conn fixture instead of a real, separately-
committing one -- so every recorded attempt disappears at this test's own teardown exactly like
the original in-memory counter did, with no separate reset function needed.
"""

from __future__ import annotations

import pytest

import webapp.rate_limit as rate_limit
from pmo_agents.config import settings
from tests.webapp.conftest import _NoCommitConnProxy


@pytest.fixture(autouse=True)
def _enable_rate_limiting(monkeypatch, pg_conn):
    monkeypatch.setattr(settings, "rate_limiting_enabled", True)
    monkeypatch.setattr(rate_limit, "_rate_limit_conn", lambda: _NoCommitConnProxy(pg_conn))


def test_login_allows_attempts_under_the_limit(anon_client):
    for _ in range(10):
        resp = anon_client.post("/login", data={"email": "nobody@example.com", "password": "wrong"})
        assert resp.status_code == 303  # a normal "invalid credentials" redirect, not blocked


def test_login_blocks_after_exceeding_the_limit(anon_client):
    for _ in range(10):
        anon_client.post("/login", data={"email": "nobody@example.com", "password": "wrong"})
    resp = anon_client.post("/login", data={"email": "nobody@example.com", "password": "wrong"})
    assert resp.status_code == 429


def test_password_reset_shares_the_login_bucket(anon_client):
    """Forgot-password is the other anonymous credential route; exhausting login attempts also blocks
    it, so it cannot be used to keep probing from the same address."""
    for _ in range(10):
        anon_client.post("/login", data={"email": "nobody@example.com", "password": "wrong"})
    resp = anon_client.post("/forgot-password", data={"email": "nobody@example.com"})
    assert resp.status_code == 429


def test_forged_x_forwarded_for_does_not_open_a_fresh_bucket(anon_client):
    """X-Forwarded-For's leftmost entry is caller-controlled, so rotating fake values must not
    reset the count. The edge-set X-Real-IP stays the same across every attempt, as it does in
    production."""
    for i in range(10):
        anon_client.post("/login", data={"email": "nobody@example.com", "password": "wrong"},
                         headers={"X-Forwarded-For": f"203.0.113.{i}", "X-Real-IP": "198.51.100.5"})
    resp = anon_client.post("/login", data={"email": "nobody@example.com", "password": "wrong"},
                            headers={"X-Forwarded-For": "203.0.113.200", "X-Real-IP": "198.51.100.5"})
    assert resp.status_code == 429


def test_forged_x_forwarded_for_without_a_proxy_uses_the_socket_address(anon_client):
    """With no edge in front (a local run), a forged X-Forwarded-For is ignored entirely and the
    connecting address is the bucket."""
    for i in range(10):
        anon_client.post("/login", data={"email": "nobody@example.com", "password": "wrong"},
                         headers={"X-Forwarded-For": f"203.0.113.{i}"})
    resp = anon_client.post("/login", data={"email": "nobody@example.com", "password": "wrong"},
                            headers={"X-Forwarded-For": "203.0.113.200"})
    assert resp.status_code == 429


def test_distinct_clients_behind_the_edge_get_separate_buckets(anon_client):
    """The edge-set X-Real-IP keys the bucket, so one visitor exhausting their attempts doesn't
    block another visitor who shares the same CDN hop."""
    for _ in range(10):
        anon_client.post("/login", data={"email": "nobody@example.com", "password": "wrong"},
                         headers={"X-Forwarded-For": "198.51.100.5, 152.233.39.33", "X-Real-IP": "198.51.100.5"})
    blocked = anon_client.post("/login", data={"email": "nobody@example.com", "password": "wrong"},
                               headers={"X-Forwarded-For": "198.51.100.5, 152.233.39.33", "X-Real-IP": "198.51.100.5"})
    other = anon_client.post("/login", data={"email": "nobody@example.com", "password": "wrong"},
                             headers={"X-Forwarded-For": "198.51.100.6, 152.233.39.33", "X-Real-IP": "198.51.100.6"})
    assert blocked.status_code == 429
    assert other.status_code == 303
