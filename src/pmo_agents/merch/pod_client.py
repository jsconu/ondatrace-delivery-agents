"""Print-on-demand fulfillment via Printful -- the only module that talks to Printful's API
(mirrors llm_client.py/stripe_client.py/slack_client.py's exact "one real client behind a
Protocol" precedent). Submitting an order is a real, deliberate action with real-world
cost/production consequences once configured -- never triggered automatically by a webhook or any
other background process; only an explicit operator click (the /admin/merch fulfillment queue) or
CLI command calls this.

Real API shape confirmed directly against Printful's own docs (developers.printful.com) this
session, not guessed: POST https://api.printful.com/orders, Authorization: Bearer <token>, a JSON
body of {external_id, recipient: {name, address1, address2, city, state_code, country_code, zip},
items: [{variant_id, quantity}]}, response {code, result: {id, status}}. Re-confirm the exact field
names against a real account/live docs before actually submitting a real order -- this was
verified via documentation excerpts, not a live authenticated call (no account exists yet).
"""

from __future__ import annotations

from typing import Protocol

import httpx

from pmo_agents.config import settings

_BASE_URL = "https://api.printful.com"


class PrintOnDemandError(Exception):
    """A real API/network failure submitting an order -- distinct from PrintOnDemandClient simply
    being unconfigured (see tools.py's own separate, earlier check for that)."""


class PrintOnDemandClient(Protocol):
    def submit_order(self, variant_id: str, external_id: str, recipient: dict) -> dict: ...


class PrintfulClient:
    def __init__(self):
        self._client = httpx.Client(
            base_url=_BASE_URL,
            headers={"Authorization": f"Bearer {settings.printful_api_key}"},
            timeout=30.0,
        )

    def submit_order(self, variant_id: str, external_id: str, recipient: dict) -> dict:
        """recipient: {"name", "address1", "address2"?, "city", "state_code", "country_code",
        "zip"}. Returns {"pod_order_id": str, "status": str}. Raises PrintOnDemandError on any
        HTTP/network failure -- callers (tools.py::submit_order_to_pod) catch this and record it
        as a 'failed' fulfillment_status rather than letting it propagate raw."""
        try:
            response = self._client.post(
                "/orders",
                json={
                    "external_id": external_id,
                    "recipient": recipient,
                    "items": [{"variant_id": variant_id, "quantity": 1}],
                },
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise PrintOnDemandError(str(exc)) from exc

        data = response.json().get("result") or {}
        order_id = data.get("id")
        if order_id is None:
            raise PrintOnDemandError(f"Printful response had no order id: {response.text}")
        return {"pod_order_id": str(order_id), "status": data.get("status", "unknown")}
