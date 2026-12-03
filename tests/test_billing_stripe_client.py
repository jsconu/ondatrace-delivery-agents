"""The one piece of Stripe integration that cannot be tested through FakeStripeClient (which
trusts its caller and does no real signature check) -- signature verification is pure HMAC +
timestamp logic, no network call, so it's tested here against the REAL `stripe` SDK directly.
"""

from __future__ import annotations

import hashlib
import hmac
import time

import pytest
import stripe

from pmo_agents.billing.stripe_client import RealStripeClient
from pmo_agents.config import settings

_TEST_WEBHOOK_SECRET = "whsec_test_secret_for_offline_tests_only"


def _sign(payload: bytes, secret: str, timestamp: int | None = None) -> str:
    timestamp = timestamp if timestamp is not None else int(time.time())
    signed_payload = f"{timestamp}.".encode() + payload
    signature = hmac.new(secret.encode(), signed_payload, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={signature}"


@pytest.fixture()
def real_stripe_client(monkeypatch):
    monkeypatch.setattr(settings, "stripe_webhook_secret", _TEST_WEBHOOK_SECRET)
    monkeypatch.setattr(settings, "stripe_secret_key", "sk_test_dummy")
    return RealStripeClient()


def test_valid_signature_is_accepted(real_stripe_client):
    payload = b'{"id": "evt_1", "type": "checkout.session.completed", "data": {"object": {}}}'
    sig_header = _sign(payload, _TEST_WEBHOOK_SECRET)

    event = real_stripe_client.construct_webhook_event(payload, sig_header)
    assert event["id"] == "evt_1"


def test_tampered_signature_is_rejected(real_stripe_client):
    payload = b'{"id": "evt_1", "type": "checkout.session.completed", "data": {"object": {}}}'
    sig_header = _sign(payload, "wrong_secret_entirely")

    with pytest.raises(stripe.SignatureVerificationError):
        real_stripe_client.construct_webhook_event(payload, sig_header)


def test_tampered_payload_after_signing_is_rejected(real_stripe_client):
    payload = b'{"id": "evt_1", "type": "checkout.session.completed", "data": {"object": {}}}'
    sig_header = _sign(payload, _TEST_WEBHOOK_SECRET)
    tampered_payload = b'{"id": "evt_1", "type": "customer.subscription.deleted", "data": {"object": {}}}'

    with pytest.raises(stripe.SignatureVerificationError):
        real_stripe_client.construct_webhook_event(tampered_payload, sig_header)


def test_missing_signature_header_is_rejected(real_stripe_client):
    payload = b'{"id": "evt_1", "type": "checkout.session.completed", "data": {"object": {}}}'

    with pytest.raises(stripe.SignatureVerificationError):
        real_stripe_client.construct_webhook_event(payload, "")


def test_verified_event_is_a_plain_dict_all_the_way_down(real_stripe_client):
    """The webhook handlers call .get() on the event's object; Stripe's own objects have no .get."""
    payload = (b'{"id": "evt_2", "type": "checkout.session.completed", '
               b'"data": {"object": {"metadata": {"kind": "merch_purchase"}}}}')
    event = real_stripe_client.construct_webhook_event(payload, _sign(payload, _TEST_WEBHOOK_SECRET))

    assert type(event) is dict
    assert event["data"]["object"].get("metadata").get("kind") == "merch_purchase"


def test_subscription_checkout_takes_promotion_codes_and_a_card(real_stripe_client, monkeypatch):
    """Pilots enter their pilot code on Stripe's page; the card is collected either way so the
    subscription carries on, paid, when the code runs out."""
    sent = {}

    class _Session:
        url = "https://checkout.stripe.example/cs_1"

    def _create(params=None, options=None):
        sent.update(params)
        return _Session()

    monkeypatch.setattr(real_stripe_client._client.v1.checkout.sessions, "create", _create)
    real_stripe_client.create_checkout_session("cus_1", "org_1", ["price_a"], "https://s", "https://c")

    assert sent["allow_promotion_codes"] is True
    assert sent["payment_method_collection"] == "always"
    assert "payment_method_types" not in sent
