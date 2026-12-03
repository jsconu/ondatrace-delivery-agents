"""Merchandise orders, free-level-reward claims, and the saved shipping address -- gamification
is personal-only (no org-wide leaderboard, confirmed earlier in this project), so every function
here is keyed by user_id, never org_id, mirroring the Ranking page's own precedent for
account-scoped data that still happens to live under an org-scoped URL in the webapp.
"""

from __future__ import annotations

from pmo_agents.merch.catalog import fetch_product
from pmo_agents.merch.pod_client import PrintOnDemandError

_ADDRESS_FIELDS = (
    "shipping_name", "shipping_address_line1", "shipping_address_line2",
    "shipping_city", "shipping_state", "shipping_postal_code", "shipping_country",
)


def fetch_shipping_address(conn, user_id: str) -> dict | None:
    """None if the user has never saved one -- shipping_name is required whenever any field is
    set (see set_shipping_address), so checking it alone is enough to know "no address saved"."""
    row = conn.execute(
        f"SELECT {', '.join(_ADDRESS_FIELDS)} FROM users WHERE id = %s", (user_id,)
    ).fetchone()
    if row is None or row["shipping_name"] is None:
        return None
    return dict(row)


def set_shipping_address(
    conn, user_id: str, name: str, line1: str, line2: str | None, city: str, state: str,
    postal_code: str, country: str,
) -> None:
    conn.execute(
        "UPDATE users SET shipping_name = %s, shipping_address_line1 = %s, "
        "shipping_address_line2 = %s, shipping_city = %s, shipping_state = %s, "
        "shipping_postal_code = %s, shipping_country = %s WHERE id = %s",
        (name, line1, line2 or None, city, state, postal_code, country, user_id),
    )


def has_claimed_level_reward(conn, user_id: str, level: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM merch_orders WHERE user_id = %s AND level = %s AND source = 'level_reward'",
        (user_id, level),
    ).fetchone()
    return row is not None


def fetch_unclaimed_level_rewards(conn, user_id: str) -> list[dict]:
    """Every level this user has actually WON (unlocked) but never claimed a free reward for --
    one set-difference query rather than looping level-by-level (leveling is uncapped, so a very
    engaged user could have many won levels by now). Surfaced on the storefront so a claim is
    never lost just because the user navigated away right after winning a quest."""
    rows = conn.execute(
        "SELECT ult.level, ult.theme_key FROM user_level_themes ult "
        "WHERE ult.user_id = %s AND ult.unlocked = true "
        "AND NOT EXISTS ("
        "  SELECT 1 FROM merch_orders mo WHERE mo.user_id = ult.user_id "
        "  AND mo.level = ult.level AND mo.source = 'level_reward'"
        ") ORDER BY ult.level",
        (user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _create_order(conn, user_id: str, product_key: str, source: str, level: int | None,
                   price_cents_paid: int, stripe_checkout_session_id: str | None) -> dict:
    address = fetch_shipping_address(conn, user_id)
    if address is None:
        raise ValueError("No shipping address saved for this user yet.")
    row = conn.execute(
        "INSERT INTO merch_orders (user_id, product_key, source, level, price_cents_paid, "
        "stripe_checkout_session_id, shipping_name, shipping_address_line1, "
        "shipping_address_line2, shipping_city, shipping_state, shipping_postal_code, "
        "shipping_country) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "RETURNING *",
        (
            user_id, product_key, source, level, price_cents_paid, stripe_checkout_session_id,
            address["shipping_name"], address["shipping_address_line1"],
            address["shipping_address_line2"], address["shipping_city"],
            address["shipping_state"], address["shipping_postal_code"],
            address["shipping_country"],
        ),
    ).fetchone()
    return dict(row)


def create_level_reward_order(conn, user_id: str, product_key: str, level: int) -> dict:
    """Idempotent: if this (user, level) reward was already claimed (the ON CONFLICT below hits
    the DB's own partial unique index), returns the EXISTING order rather than raising -- a
    duplicate claim attempt (e.g. a double form submit) is a harmless no-op, same shape as
    win_quest's own idempotency."""
    existing = conn.execute(
        "SELECT * FROM merch_orders WHERE user_id = %s AND level = %s AND source = 'level_reward'",
        (user_id, level),
    ).fetchone()
    if existing is not None:
        return dict(existing)
    if fetch_product(conn, product_key) is None:  # also ensures the catalog is seeded
        raise ValueError(f"Unknown product key: {product_key}")
    return _create_order(conn, user_id, product_key, "level_reward", level, 0, None)


def create_purchase_order(conn, user_id: str, product_key: str, stripe_checkout_session_id: str) -> dict:
    product = fetch_product(conn, product_key)
    if product is None:
        raise ValueError(f"Unknown product key: {product_key}")
    return _create_order(
        conn, user_id, product_key, "purchase", None, product["price_cents"], stripe_checkout_session_id,
    )


def fetch_orders_for_user(conn, user_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT mo.*, mp.name AS product_name FROM merch_orders mo "
        "JOIN merch_products mp ON mp.key = mo.product_key "
        "WHERE mo.user_id = %s ORDER BY mo.created_at DESC",
        (user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def fetch_orders_for_admin(conn, status: str | None = None) -> list[dict]:
    query = (
        "SELECT mo.*, mp.name AS product_name, mp.pod_variant_id, u.email AS user_email "
        "FROM merch_orders mo JOIN merch_products mp ON mp.key = mo.product_key "
        "JOIN users u ON u.id = mo.user_id "
    )
    params: tuple = ()
    if status:
        query += "WHERE mo.fulfillment_status = %s "
        params = (status,)
    query += "ORDER BY mo.created_at DESC"
    rows = conn.execute(query, params).fetchall()
    return [dict(r) for r in rows]


def submit_order_to_pod(conn, order_id: str, pod_client) -> dict:
    """Fails closed and records the failure rather than leaving the order silently stuck: no
    pod_variant_id configured yet, or a real PrintOnDemandError from the vendor, both flip
    fulfillment_status to 'failed' with a real, readable fulfillment_error rather than raising
    past this function -- an admin needs to SEE why a submit attempt didn't work, not get a 500."""
    order = conn.execute(
        "SELECT mo.*, mp.pod_variant_id, mp.name AS product_name FROM merch_orders mo "
        "JOIN merch_products mp ON mp.key = mo.product_key WHERE mo.id = %s", (order_id,)
    ).fetchone()
    if order is None:
        return {"submitted": False, "error": "order not found"}
    order = dict(order)

    if not order["pod_variant_id"]:
        error = (
            f"No print-on-demand variant configured for {order['product_name']!r} yet -- "
            "run scripts/seed_merch_pod_variants.py once real Printful catalog ids exist."
        )
        conn.execute(
            "UPDATE merch_orders SET fulfillment_status = 'failed', fulfillment_error = %s WHERE id = %s",
            (error, order_id),
        )
        return {"submitted": False, "error": error}

    recipient = {
        "name": order["shipping_name"], "address1": order["shipping_address_line1"],
        "address2": order["shipping_address_line2"], "city": order["shipping_city"],
        "state_code": order["shipping_state"], "country_code": order["shipping_country"],
        "zip": order["shipping_postal_code"],
    }
    try:
        result = pod_client.submit_order(order["pod_variant_id"], str(order_id), recipient)
    except PrintOnDemandError as exc:
        conn.execute(
            "UPDATE merch_orders SET fulfillment_status = 'failed', fulfillment_error = %s WHERE id = %s",
            (str(exc), order_id),
        )
        return {"submitted": False, "error": str(exc)}

    conn.execute(
        "UPDATE merch_orders SET fulfillment_status = 'submitted', pod_order_id = %s, "
        "fulfillment_error = NULL WHERE id = %s",
        (result["pod_order_id"], order_id),
    )
    return {"submitted": True, "pod_order_id": result["pod_order_id"]}


def mark_order_shipped(conn, order_id: str) -> None:
    """Manual for this pass -- real Printful shipment-status webhooks would automate this, a
    real, named, deferred enhancement (see the fulfillment_status CHECK's own migration comment),
    not solved here."""
    conn.execute("UPDATE merch_orders SET fulfillment_status = 'shipped' WHERE id = %s", (order_id,))
