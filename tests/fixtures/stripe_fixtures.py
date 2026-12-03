"""FakeStripeClient -- mirrors tests/fixtures/personas.py::FakeLLMClient's role exactly: lets
webapp route tests exercise real billing logic (customer/checkout/subscription creation, item
add/remove) without ever calling the real Stripe API. `construct_webhook_event` trusts its caller
(no real HMAC signature check) -- signature verification itself is proven separately, against the
real `stripe` SDK, in tests/test_billing_stripe_client.py, since that's the one piece of Stripe
integration this fake cannot stand in for.
"""

from __future__ import annotations

import json


class FakeStripeClient:
    def __init__(self):
        self.customers: dict[str, dict] = {}
        self.subscriptions: dict[str, dict] = {}
        self.checkout_sessions: list[dict] = []
        self.portal_sessions: list[dict] = []
        self.prices: dict[str, dict] = {}
        self.invoices: list[dict] = []
        self.completed_sessions: dict[str, dict] = {}
        self._next_id = 0

    def _new_id(self, prefix: str) -> str:
        self._next_id += 1
        return f"{prefix}_{self._next_id}"

    def create_customer(self, email: str, org_id: str, name: str | None = None) -> str:
        customer_id = self._new_id("cus")
        self.customers[customer_id] = {"email": email, "org_id": org_id, "name": name}
        return customer_id

    def create_checkout_session(
        self, customer_id: str, org_id: str, price_ids: list[str], success_url: str, cancel_url: str,
        trial_period_days: int | None = None,
    ) -> str:
        session_id = self._new_id("cs")
        subscription_id = self._new_id("sub")
        items = [{"id": self._new_id("si"), "price": {"id": price_id}} for price_id in price_ids]
        self.subscriptions[subscription_id] = {
            "id": subscription_id, "status": "trialing" if trial_period_days else "active",
            "items": {"data": items},
        }
        self.checkout_sessions.append({
            "id": session_id, "customer_id": customer_id, "org_id": org_id,
            "price_ids": price_ids, "subscription_id": subscription_id,
            "trial_period_days": trial_period_days, "success_url": success_url, "cancel_url": cancel_url,
        })
        return f"https://checkout.stripe.example/{session_id}"

    def create_one_time_checkout_session(
        self, customer_email: str, client_reference_id: str, product_name: str,
        unit_amount_cents: int, success_url: str, cancel_url: str, metadata: dict,
    ) -> str:
        session_id = self._new_id("cs")
        self.checkout_sessions.append({
            "id": session_id, "mode": "payment", "customer_email": customer_email,
            "client_reference_id": client_reference_id, "product_name": product_name,
            "unit_amount_cents": unit_amount_cents, "metadata": metadata,
        })
        return f"https://checkout.stripe.example/{session_id}"

    def create_billing_portal_session(self, customer_id: str, return_url: str) -> str:
        self.portal_sessions.append({"customer_id": customer_id, "return_url": return_url})
        return "https://billing.stripe.example/portal-session"

    def get_subscription(self, subscription_id: str) -> dict:
        return self.subscriptions[subscription_id]

    def get_checkout_session(self, session_id: str) -> dict:
        if session_id not in self.completed_sessions:
            raise LookupError(session_id)
        return self.completed_sessions[session_id]

    def modify_subscription_items(
        self, subscription_id: str, add_price_ids: list[str], remove_item_ids: list[str],
    ) -> None:
        sub = self.subscriptions[subscription_id]
        items = [item for item in sub["items"]["data"] if item["id"] not in remove_item_ids]
        for price_id in add_price_ids:
            items.append({"id": self._new_id("si"), "price": {"id": price_id}})
        sub["items"]["data"] = items

    def change_subscription_prices(self, subscription_id: str, new_price_by_item: dict[str, str]) -> None:
        for item in self.subscriptions[subscription_id]["items"]["data"]:
            if item["id"] in new_price_by_item:
                item["price"] = {"id": new_price_by_item[item["id"]]}

    def construct_webhook_event(self, payload: bytes, sig_header: str) -> dict:
        return json.loads(payload)

    def add_price(self, price_id: str, unit_amount: int, interval: str | None = "month") -> None:
        self.prices[price_id] = {
            "id": price_id, "active": True, "unit_amount": unit_amount, "currency": "usd",
            "type": "recurring" if interval else "one_time",
            "recurring": {"interval": interval} if interval else None,
        }

    def get_price(self, price_id: str) -> dict:
        return self.prices[price_id]

    def create_invoice_subscription(
        self, customer_id: str, org_id: str, price_id: str, days_until_due: int,
    ) -> str:
        subscription_id = self._new_id("sub")
        self.subscriptions[subscription_id] = {
            "id": subscription_id, "status": "active", "customer": customer_id,
            "collection_method": "send_invoice", "days_until_due": days_until_due,
            "items": {"data": [{"id": self._new_id("si"), "price": {"id": price_id}}]},
        }
        return subscription_id

    def send_one_off_invoice(
        self, customer_id: str, org_id: str, price_id: str, days_until_due: int,
    ) -> str:
        invoice_id = self._new_id("in")
        self.invoices.append({
            "id": invoice_id, "customer": customer_id, "price_id": price_id,
            "days_until_due": days_until_due, "sent": True,
        })
        return invoice_id
