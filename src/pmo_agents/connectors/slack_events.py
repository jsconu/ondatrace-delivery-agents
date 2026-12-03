"""Slack Events API webhook signature verification (Phase D). Pure -- no HTTP client, no Slack API
call, no database -- unlike slack_client.py's Protocol-based seam (which exists because it makes
real outbound calls a test needs to fake), this is local HMAC arithmetic over bytes already in
hand, so a plain function is the right amount of machinery, not a Protocol/fake pair.

Confirmed directly against Slack's own "Verifying requests from Slack" documentation
(https://api.slack.com/authentication/verifying-requests-from-slack), not from memory -- re-verify
if this stops working, since vendor docs can drift.
"""

from __future__ import annotations

import hashlib
import hmac
import time

# Slack's own recommended replay-protection window: reject a request whose timestamp is further
# from now than this, even with a correct signature (an attacker who captured a real signed
# request long ago could otherwise replay it forever).
_MAX_CLOCK_SKEW_SECONDS = 60 * 5


def verify_slack_signature(
    body: bytes, timestamp: str, signature: str, signing_secret: str, now: float | None = None,
) -> bool:
    """False for ANY problem -- a missing/malformed header, a stale timestamp, an unconfigured
    secret, or a genuine HMAC mismatch. Callers reject with one flat 400 rather than branching on
    which of these it was, so a probing attacker learns nothing from the response about why a
    forged request failed."""
    if not timestamp or not signature or not signing_secret:
        return False
    try:
        request_time = int(timestamp)
    except ValueError:
        return False

    current_time = now if now is not None else time.time()
    if abs(current_time - request_time) > _MAX_CLOCK_SKEW_SECONDS:
        return False

    basestring = f"v0:{timestamp}:".encode("ascii") + body
    expected_signature = "v0=" + hmac.new(signing_secret.encode("utf-8"), basestring, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected_signature, signature)
