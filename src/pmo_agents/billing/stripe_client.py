"""The only module that imports `stripe` (Phase 40) -- mirrors llm_client.py's exact precedent
(the only module importing `anthropic`). Everything downstream (webapp routes, the webhook
handler) depends only on the StripeClient protocol, so tests can swap in a FakeStripeClient
without ever calling the real Stripe API, the same way every agent's own test suite runs against
FakeLLMClient instead of the real Claude API.
"""

from __future__ import annotations

from typing import Protocol

from pmo_agents.config import settings


class StripeClient(Protocol):
    def create_customer(self, email: str, org_id: str, name: str | None = None) -> str: ...
    def create_checkout_session(
        self, customer_id: str, org_id: str, price_ids: list[str], success_url: str, cancel_url: str,
        trial_period_days: int | None = None,
    ) -> str: ...
    def create_one_time_checkout_session(
        self, customer_email: str, client_reference_id: str, product_name: str,
        unit_amount_cents: int, success_url: str, cancel_url: str, metadata: dict,
    ) -> str: ...
    def create_billing_portal_session(self, customer_id: str, return_url: str) -> str: ...
    def get_subscription(self, subscription_id: str) -> dict: ...
    def get_checkout_session(self, session_id: str) -> dict: ...
    def modify_subscription_items(
        self, subscription_id: str, add_price_ids: list[str], remove_item_ids: list[str],
    ) -> None: ...
    def change_subscription_prices(self, subscription_id: str, new_price_by_item: dict[str, str]) -> None: ...
    def construct_webhook_event(self, payload: bytes, sig_header: str) -> dict: ...
    def get_price(self, price_id: str) -> dict: ...
    def create_invoice_subscription(
        self, customer_id: str, org_id: str, price_id: str, days_until_due: int,
    ) -> str: ...
    def send_one_off_invoice(
        self, customer_id: str, org_id: str, price_id: str, days_until_due: int,
    ) -> str: ...


class RealStripeClient:
    """Calls go through a StripeClient instance (the module-level `stripe.api_key` pattern is
    deprecated in every current SDK). Every return value is converted to plain dicts/strings with
    to_dict(): Stripe's own objects are not dicts (no .get), and everything downstream of this
    module -- the webhook handlers especially -- works on plain dicts, the same shape the fake
    client returns in tests."""

    def __init__(self):
        import stripe

        self._stripe = stripe
        self._client = stripe.StripeClient(settings.stripe_secret_key or "")

    def create_customer(self, email: str, org_id: str, name: str | None = None) -> str:
        params = {"email": email, "metadata": {"org_id": org_id}}
        if name:
            params["name"] = name
        customer = self._client.v1.customers.create(
            params=params,
            options={"idempotency_key": f"org-customer-{org_id}"},
        )
        return customer.id

    def create_checkout_session(
        self, customer_id: str, org_id: str, price_ids: list[str], success_url: str, cancel_url: str,
        trial_period_days: int | None = None,
    ) -> str:
        subscription_data: dict = {"metadata": {"org_id": org_id}}
        if trial_period_days:
            subscription_data["trial_period_days"] = trial_period_days
        session = self._client.v1.checkout.sessions.create(params={
            "customer": customer_id,
            "mode": "subscription",
            "line_items": [{"price": price_id, "quantity": 1} for price_id in price_ids],
            "client_reference_id": org_id,
            "subscription_data": subscription_data,
            # Pilots type their pilot promotion code here (free for the pilot period). The card is
            # still collected, so the subscription simply carries on, paid, when the code runs out.
            "allow_promotion_codes": True,
            "payment_method_collection": "always",
            # Stripe Managed Payments: Stripe is the merchant of record for the AI agent and
            # handles sales tax, fraud and disputes. The account turns it on by default; say so.
            "managed_payments": {"enabled": True},
            "success_url": success_url,
            "cancel_url": cancel_url,
        })
        return session.url

    def create_one_time_checkout_session(
        self, customer_email: str, client_reference_id: str, product_name: str,
        unit_amount_cents: int, success_url: str, cancel_url: str, metadata: dict,
    ) -> str:
        """A genuine one-time payment (mode="payment", not "subscription") -- used for
        merchandise, not agent-entitlement billing. price_data is built inline rather than
        requiring a pre-created Stripe Price object (unlike agent_billing_plans, which does need
        one for subscription billing) -- Checkout supports this directly for one-time line items,
        so merch needs zero manual Stripe-dashboard setup beyond the account itself. metadata is
        what lets the webhook handler tell a merch purchase apart from an org's own agent-billing
        checkout, since both fire the identical checkout.session.completed event type."""
        session = self._client.v1.checkout.sessions.create(params={
            "customer_email": customer_email,
            "mode": "payment",
            "line_items": [{
                "price_data": {
                    "currency": "usd",
                    "product_data": {"name": product_name},
                    "unit_amount": unit_amount_cents,
                },
                "quantity": 1,
            }],
            "client_reference_id": client_reference_id,
            "metadata": metadata,
            # Physical goods aren't eligible for Managed Payments, which the account turns on by
            # default.
            "managed_payments": {"enabled": False},
            "success_url": success_url,
            "cancel_url": cancel_url,
        })
        return session.url

    def create_billing_portal_session(self, customer_id: str, return_url: str) -> str:
        session = self._client.v1.billing_portal.sessions.create(
            params={"customer": customer_id, "return_url": return_url},
        )
        return session.url

    def get_subscription(self, subscription_id: str) -> dict:
        return self._client.v1.subscriptions.retrieve(subscription_id).to_dict()

    def get_checkout_session(self, session_id: str) -> dict:
        return self._client.v1.checkout.sessions.retrieve(session_id).to_dict()

    def modify_subscription_items(
        self, subscription_id: str, add_price_ids: list[str], remove_item_ids: list[str],
    ) -> None:
        items = [{"price": price_id} for price_id in add_price_ids]
        items += [{"id": item_id, "deleted": True} for item_id in remove_item_ids]
        if items:
            self._client.v1.subscriptions.update(subscription_id, params={"items": items})

    def change_subscription_prices(self, subscription_id: str, new_price_by_item: dict[str, str]) -> None:
        """Move existing items to other prices (a change of team size). Stripe prorates by default:
        the difference shows on the next invoice, and nothing is charged during a free trial."""
        items = [{"id": item_id, "price": price_id} for item_id, price_id in new_price_by_item.items()]
        if items:
            self._client.v1.subscriptions.update(subscription_id, params={"items": items})

    def construct_webhook_event(self, payload: bytes, sig_header: str) -> dict:
        event = self._client.construct_event(payload, sig_header, settings.stripe_webhook_secret)
        return event.to_dict()

    def get_price(self, price_id: str) -> dict:
        return self._client.v1.prices.retrieve(price_id).to_dict()

    def create_invoice_subscription(
        self, customer_id: str, org_id: str, price_id: str, days_until_due: int,
    ) -> str:
        """A subscription paid by invoice: Stripe emails one each period instead of charging a
        saved card."""
        subscription = self._client.v1.subscriptions.create(
            params={
                "customer": customer_id,
                "items": [{"price": price_id}],
                "collection_method": "send_invoice",
                "days_until_due": days_until_due,
                "metadata": {"org_id": org_id, "kind": "invoice_billing"},
            },
            options={"idempotency_key": f"invoice-subscription-{org_id}-{price_id}"},
        )
        return subscription.id

    def send_one_off_invoice(
        self, customer_id: str, org_id: str, price_id: str, days_until_due: int,
    ) -> str:
        invoice = self._client.v1.invoices.create(params={
            "customer": customer_id,
            "collection_method": "send_invoice",
            "days_until_due": days_until_due,
            "pending_invoice_items_behavior": "exclude",
            "metadata": {"org_id": org_id, "kind": "invoice_billing"},
        })
        self._client.v1.invoice_items.create(params={
            "customer": customer_id, "invoice": invoice.id, "pricing": {"price": price_id},
        })
        self._client.v1.invoices.finalize_invoice(invoice.id)
        self._client.v1.invoices.send_invoice(invoice.id)
        return invoice.id
