import pytest

from pmo_agents.merch.tools import (
    create_level_reward_order,
    create_purchase_order,
    fetch_orders_for_admin,
    fetch_orders_for_user,
    fetch_shipping_address,
    fetch_unclaimed_level_rewards,
    has_claimed_level_reward,
    mark_order_shipped,
    set_shipping_address,
    submit_order_to_pod,
)
from tests.fixtures.gamification_fixtures import seed_user
from tests.fixtures.printful_fixtures import FakePrintOnDemandClient


def _seed_address(conn, user_id):
    set_shipping_address(
        conn, user_id, "Jane Doe", "123 Main St", None, "Springfield", "IL", "62701", "US",
    )


def test_fetch_shipping_address_none_when_unset(pg_conn):
    user_id = seed_user(pg_conn)
    assert fetch_shipping_address(pg_conn, user_id) is None


def test_set_and_fetch_shipping_address_round_trips(pg_conn):
    user_id = seed_user(pg_conn)
    _seed_address(pg_conn, user_id)
    address = fetch_shipping_address(pg_conn, user_id)
    assert address["shipping_name"] == "Jane Doe"
    assert address["shipping_city"] == "Springfield"


def test_create_level_reward_order_requires_a_saved_address(pg_conn):
    user_id = seed_user(pg_conn)
    with pytest.raises(ValueError):
        create_level_reward_order(pg_conn, user_id, "tshirt_superhero", 2)


def test_create_level_reward_order_is_free_and_tagged_by_level(pg_conn):
    user_id = seed_user(pg_conn)
    _seed_address(pg_conn, user_id)
    order = create_level_reward_order(pg_conn, user_id, "tshirt_superhero", 2)
    assert order["source"] == "level_reward"
    assert order["level"] == 2
    assert order["price_cents_paid"] == 0
    assert order["shipping_city"] == "Springfield"


def test_create_level_reward_order_is_idempotent_per_level(pg_conn):
    user_id = seed_user(pg_conn)
    _seed_address(pg_conn, user_id)
    first = create_level_reward_order(pg_conn, user_id, "tshirt_superhero", 2)
    second = create_level_reward_order(pg_conn, user_id, "tshirt_superhero", 2)
    assert first["id"] == second["id"]

    count = pg_conn.execute(
        "SELECT count(*) AS c FROM merch_orders WHERE user_id = %s AND level = 2", (user_id,)
    ).fetchone()["c"]
    assert count == 1


def test_has_claimed_level_reward(pg_conn):
    user_id = seed_user(pg_conn)
    _seed_address(pg_conn, user_id)
    assert has_claimed_level_reward(pg_conn, user_id, 2) is False
    create_level_reward_order(pg_conn, user_id, "tshirt_superhero", 2)
    assert has_claimed_level_reward(pg_conn, user_id, 2) is True


def test_create_purchase_order_uses_the_real_product_price(pg_conn):
    user_id = seed_user(pg_conn)
    _seed_address(pg_conn, user_id)
    order = create_purchase_order(pg_conn, user_id, "mug_logo", "cs_test_123")
    assert order["source"] == "purchase"
    assert order["price_cents_paid"] == 1500
    assert order["stripe_checkout_session_id"] == "cs_test_123"
    assert order["level"] is None


def test_create_purchase_order_unknown_product_raises(pg_conn):
    user_id = seed_user(pg_conn)
    _seed_address(pg_conn, user_id)
    with pytest.raises(ValueError):
        create_purchase_order(pg_conn, user_id, "not_a_real_key", "cs_test_123")


def test_fetch_orders_for_user_only_returns_that_users_orders(pg_conn):
    u1 = seed_user(pg_conn, email="u1@example.com")
    u2 = seed_user(pg_conn, email="u2@example.com")
    _seed_address(pg_conn, u1)
    _seed_address(pg_conn, u2)
    create_purchase_order(pg_conn, u1, "mug_logo", "cs_1")
    create_purchase_order(pg_conn, u2, "mug_logo", "cs_2")

    orders = fetch_orders_for_user(pg_conn, u1)
    assert len(orders) == 1
    assert orders[0]["stripe_checkout_session_id"] == "cs_1"
    assert orders[0]["product_name"] == "pmo-agents Logo Mug"


def test_fetch_orders_for_admin_filters_by_status(pg_conn):
    user_id = seed_user(pg_conn)
    _seed_address(pg_conn, user_id)
    order = create_purchase_order(pg_conn, user_id, "mug_logo", "cs_1")

    pending = fetch_orders_for_admin(pg_conn, status="pending")
    assert any(o["id"] == order["id"] for o in pending)
    submitted = fetch_orders_for_admin(pg_conn, status="submitted")
    assert not any(o["id"] == order["id"] for o in submitted)


def test_submit_order_to_pod_fails_closed_with_no_pod_variant_configured(pg_conn):
    user_id = seed_user(pg_conn)
    _seed_address(pg_conn, user_id)
    order = create_purchase_order(pg_conn, user_id, "mug_logo", "cs_1")

    result = submit_order_to_pod(pg_conn, order["id"], FakePrintOnDemandClient())
    assert result["submitted"] is False

    row = pg_conn.execute(
        "SELECT fulfillment_status, fulfillment_error FROM merch_orders WHERE id = %s", (order["id"],)
    ).fetchone()
    assert row["fulfillment_status"] == "failed"
    assert row["fulfillment_error"]


def test_submit_order_to_pod_succeeds_with_a_configured_variant(pg_conn):
    user_id = seed_user(pg_conn)
    _seed_address(pg_conn, user_id)
    order = create_purchase_order(pg_conn, user_id, "mug_logo", "cs_1")  # seeds the catalog first
    pg_conn.execute("UPDATE merch_products SET pod_variant_id = 'variant-123' WHERE key = 'mug_logo'")

    fake_pod = FakePrintOnDemandClient()
    result = submit_order_to_pod(pg_conn, order["id"], fake_pod)
    assert result["submitted"] is True
    assert len(fake_pod.submitted_orders) == 1
    assert fake_pod.submitted_orders[0]["recipient"]["name"] == "Jane Doe"

    row = pg_conn.execute(
        "SELECT fulfillment_status, pod_order_id FROM merch_orders WHERE id = %s", (order["id"],)
    ).fetchone()
    assert row["fulfillment_status"] == "submitted"
    assert row["pod_order_id"] == result["pod_order_id"]


def test_submit_order_to_pod_records_a_real_vendor_failure(pg_conn):
    user_id = seed_user(pg_conn)
    _seed_address(pg_conn, user_id)
    order = create_purchase_order(pg_conn, user_id, "mug_logo", "cs_1")  # seeds the catalog first
    pg_conn.execute("UPDATE merch_products SET pod_variant_id = 'variant-123' WHERE key = 'mug_logo'")

    result = submit_order_to_pod(pg_conn, order["id"], FakePrintOnDemandClient(should_fail=True))
    assert result["submitted"] is False

    row = pg_conn.execute(
        "SELECT fulfillment_status, fulfillment_error FROM merch_orders WHERE id = %s", (order["id"],)
    ).fetchone()
    assert row["fulfillment_status"] == "failed"
    assert "simulated Printful outage" in row["fulfillment_error"]


def test_mark_order_shipped(pg_conn):
    user_id = seed_user(pg_conn)
    _seed_address(pg_conn, user_id)
    order = create_purchase_order(pg_conn, user_id, "mug_logo", "cs_1")

    mark_order_shipped(pg_conn, order["id"])
    row = pg_conn.execute(
        "SELECT fulfillment_status FROM merch_orders WHERE id = %s", (order["id"],)
    ).fetchone()
    assert row["fulfillment_status"] == "shipped"


def test_fetch_unclaimed_level_rewards(pg_conn):
    from pmo_agents.gamification.levels import get_or_assign_theme, win_quest

    user_id = seed_user(pg_conn)
    theme = get_or_assign_theme(pg_conn, user_id, 2)
    win_quest(pg_conn, user_id, 2)

    unclaimed = fetch_unclaimed_level_rewards(pg_conn, user_id)
    assert unclaimed == [{"level": 2, "theme_key": theme}]

    _seed_address(pg_conn, user_id)
    from pmo_agents.merch.catalog import fetch_product_for_theme

    product = fetch_product_for_theme(pg_conn, theme)
    assert product is not None
    create_level_reward_order(pg_conn, user_id, product["key"], 2)
    assert fetch_unclaimed_level_rewards(pg_conn, user_id) == []


def test_fetch_unclaimed_level_rewards_empty_for_a_fresh_user(pg_conn):
    user_id = seed_user(pg_conn)
    assert fetch_unclaimed_level_rewards(pg_conn, user_id) == []
