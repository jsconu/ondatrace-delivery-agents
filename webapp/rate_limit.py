"""Rate limiting for the most credential-brute-force-relevant routes in this app: login and password
reset, which share the login bucket (self-service signup no longer exists; the pilot is invite-only).
A fixed-window counter keyed by (bucket, client IP) -- once a client exceeds max_attempts within
window_seconds, further requests to that bucket get a 429 until the window rolls over.
Counts every attempt (successful or failed), not just failures, since an attacker doesn't announce
which of their guesses succeeded.

Backed by a real Postgres table (rate_limit_attempts, db/migrations/050_rate_limit_attempts.sql),
not in-process memory -- a security-review finding from an earlier pass: the original in-memory
counter was correct for a single instance but would silently stop protecting anything once this
app scaled to more than one Railway service instance, since each process kept its own,
independent count. Every check opens its OWN short-lived connection (_rate_limit_conn, mirroring
webapp/main.py::_tracking_conn's exact reasoning) rather than reusing the calling route's own
get_db()-provided connection, and commits immediately -- so a recorded attempt survives even if
the rest of the request later fails and its own connection rolls back, matching the original
in-memory design's own "count every attempt no matter what happens next" guarantee.
"""

from __future__ import annotations

from fastapi import HTTPException, Request

from pmo_agents.config import settings
from pmo_agents.db import get_conn


def _rate_limit_conn():
    """Real path: a fresh pooled connection via get_conn(), independent of the calling route's own
    get_db()-provided connection. Tests monkeypatch this module-level function directly (see
    tests/webapp/test_rate_limiting.py) to point at the shared pg_conn fixture instead, wrapped in
    the same no-commit proxy webapp/main.py::_tracking_conn's own test override already uses --
    keeps every recorded attempt inside that test's own rolled-back transaction rather than
    permanently landing in the real test database."""
    return get_conn()


def _client_ip(request: Request) -> str:
    # Never read X-Forwarded-For here. Its leftmost entry is whatever the caller typed unless the
    # proxy replaces the header, so trusting it lets an attacker rotate fake values into fresh
    # rate-limit buckets. Its rightmost entry is no better on Railway: measured in production
    # (2026-10-12, a request sending forged X-Forwarded-For and X-Real-IP), the edge replaced both
    # headers and delivered X-Forwarded-For as "<real client>, <CDN hop>", so the rightmost entry
    # was a shared CDN address that would put many visitors into one bucket.
    # X-Real-IP is the single value the edge sets to the connecting client, overwriting any copy
    # the caller sent, and is what Railway staff recommend for rate limiting. Without it the
    # request didn't come through the edge (a local run, or *.railway.internal, which skips the
    # edge), so the socket peer is the only address worth trusting.
    real_ip = request.headers.get("x-real-ip", "").strip()
    if real_ip:
        return real_ip
    return request.client.host if request.client else "unknown"


def check_rate_limit(request: Request, bucket: str, max_attempts: int, window_seconds: int) -> None:
    if not settings.rate_limiting_enabled:
        return

    client_key = _client_ip(request)
    with _rate_limit_conn() as conn:
        conn.execute(
            "INSERT INTO rate_limit_attempts (bucket, client_key) VALUES (%s, %s)",
            (bucket, client_key),
        )
        row = conn.execute(
            "SELECT count(*) AS n FROM rate_limit_attempts WHERE bucket = %s AND client_key = %s "
            "AND attempted_at > now() - (%s * interval '1 second')",
            (bucket, client_key, window_seconds),
        ).fetchone()
        conn.commit()

    if row["n"] > max_attempts:
        raise HTTPException(
            status_code=429,
            detail="Too many attempts -- please wait a few minutes and try again.",
        )


def login_rate_limit(request: Request) -> None:
    check_rate_limit(request, "login", max_attempts=10, window_seconds=300)

