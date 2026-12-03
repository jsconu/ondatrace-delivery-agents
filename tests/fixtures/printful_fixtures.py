"""FakePrintOnDemandClient -- mirrors tests/fixtures/stripe_fixtures.py::FakeStripeClient's role
exactly: lets order-submission tests exercise real fulfillment logic without calling the real
Printful API. Can be scripted to fail (via `should_fail`) so tools.py::submit_order_to_pod's own
failure-handling path (fulfillment_status='failed', a readable fulfillment_error) is provable
without needing a real, uncredentialed vendor outage.
"""

from __future__ import annotations

from pmo_agents.merch.pod_client import PrintOnDemandError


class FakePrintOnDemandClient:
    def __init__(self, should_fail: bool = False):
        self.should_fail = should_fail
        self.submitted_orders: list[dict] = []
        self._next_id = 0

    def submit_order(self, variant_id: str, external_id: str, recipient: dict) -> dict:
        if self.should_fail:
            raise PrintOnDemandError("simulated Printful outage")
        self._next_id += 1
        pod_order_id = f"pod_{self._next_id}"
        self.submitted_orders.append({
            "variant_id": variant_id, "external_id": external_id, "recipient": recipient,
            "pod_order_id": pod_order_id,
        })
        return {"pod_order_id": pod_order_id, "status": "draft"}
