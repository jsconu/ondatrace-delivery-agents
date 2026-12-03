"""The local Stripe test-mode run kit (scripts/lite_stripe_local_run.py): its two safety properties."""
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "lite_stripe_local_run.py"


@pytest.fixture
def kit():
    spec = importlib.util.spec_from_file_location("lite_stripe_local_run", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_events_are_signed_the_way_the_stripe_library_verifies(kit):
    import stripe
    payload = json.dumps({"id": "evt_1", "object": "event", "type": "x", "data": {"object": {}}}).encode()
    header = kit.signed_headers(payload, "whsec_local_test")["Stripe-Signature"]
    client = stripe.StripeClient("sk_test_placeholder")
    assert client.construct_event(payload, header, "whsec_local_test").id == "evt_1"
    with pytest.raises(stripe.SignatureVerificationError):
        client.construct_event(payload, header, "whsec_another_secret")


@pytest.mark.parametrize("line", ["STRIPE_SECRET_KEY=sk_live_abc", "STRIPE_SECRET_KEY=rk_live_abc", "STRIPE_SECRET_KEY="])
def test_a_key_that_is_not_a_test_key_is_refused(kit, tmp_path, monkeypatch, line):
    key_file = tmp_path / ".env.stripe-test"
    key_file.write_text(line + "\n", encoding="utf-8")
    monkeypatch.setattr(kit, "KEY_FILE", key_file)
    with pytest.raises(SystemExit):
        kit.read_key()


def test_a_test_key_is_accepted(kit, tmp_path, monkeypatch):
    key_file = tmp_path / ".env.stripe-test"
    key_file.write_text("STRIPE_SECRET_KEY=sk_test_abc\n", encoding="utf-8")
    monkeypatch.setattr(kit, "KEY_FILE", key_file)
    assert kit.read_key() == "sk_test_abc"
