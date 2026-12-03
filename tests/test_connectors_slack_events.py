import hashlib
import hmac

from pmo_agents.connectors.slack_events import verify_slack_signature

SECRET = "test-signing-secret"
BODY = b'{"type":"url_verification","challenge":"abc123"}'
TIMESTAMP = "1700000000"


def _sign(body: bytes, timestamp: str, secret: str = SECRET) -> str:
    basestring = f"v0:{timestamp}:".encode("ascii") + body
    return "v0=" + hmac.new(secret.encode("utf-8"), basestring, hashlib.sha256).hexdigest()


def test_a_correctly_signed_request_verifies():
    signature = _sign(BODY, TIMESTAMP)

    assert verify_slack_signature(BODY, TIMESTAMP, signature, SECRET, now=1700000000.0) is True


def test_a_tampered_body_fails():
    signature = _sign(BODY, TIMESTAMP)

    assert verify_slack_signature(b'{"type":"tampered"}', TIMESTAMP, signature, SECRET, now=1700000000.0) is False


def test_the_wrong_secret_fails():
    signature = _sign(BODY, TIMESTAMP)

    assert verify_slack_signature(BODY, TIMESTAMP, signature, "wrong-secret", now=1700000000.0) is False


def test_a_stale_timestamp_fails_even_with_a_correct_signature():
    """Replay protection: a captured, correctly-signed request from 10 minutes ago must not verify
    just because the HMAC still checks out."""
    signature = _sign(BODY, TIMESTAMP)

    assert verify_slack_signature(BODY, TIMESTAMP, signature, SECRET, now=1700000000.0 + 600) is False


def test_a_future_timestamp_beyond_the_skew_window_also_fails():
    signature = _sign(BODY, TIMESTAMP)

    assert verify_slack_signature(BODY, TIMESTAMP, signature, SECRET, now=1700000000.0 - 600) is False


def test_missing_or_malformed_inputs_all_fail_closed():
    signature = _sign(BODY, TIMESTAMP)

    assert verify_slack_signature(BODY, "", signature, SECRET) is False
    assert verify_slack_signature(BODY, TIMESTAMP, "", SECRET) is False
    assert verify_slack_signature(BODY, TIMESTAMP, signature, "") is False
    assert verify_slack_signature(BODY, "not-a-number", signature, SECRET) is False
