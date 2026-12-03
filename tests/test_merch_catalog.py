from pmo_agents.gamification.levels import NON_ROBOT_THEMES
from pmo_agents.merch.catalog import MERCH_CATALOG, fetch_all_products, fetch_product, fetch_product_for_theme


def test_every_non_robot_theme_has_a_flagship_product():
    """The free-level-reward claim flow (quest.py) needs a real product for every theme a level
    can unlock -- robot (Level 1) never needs one, since it never requires winning a quest."""
    catalog_themes = {p["theme"] for p in MERCH_CATALOG if p["theme"]}
    for theme in NON_ROBOT_THEMES:
        assert theme in catalog_themes, f"missing a merch product for theme {theme!r}"


def test_fetch_all_products_seeds_and_returns_the_full_catalog(pg_conn):
    products = fetch_all_products(pg_conn)
    assert len(products) == len(MERCH_CATALOG)
    keys = {p["key"] for p in products}
    assert keys == {p["key"] for p in MERCH_CATALOG}


def test_fetch_product_returns_a_real_row(pg_conn):
    product = fetch_product(pg_conn, "tshirt_robot")
    assert product["name"] == "Robot Mode T-Shirt"
    assert product["price_cents"] == 2500


def test_fetch_product_unknown_key_returns_none(pg_conn):
    assert fetch_product(pg_conn, "not_a_real_key") is None


def test_fetch_product_for_theme(pg_conn):
    product = fetch_product_for_theme(pg_conn, "superhero")
    assert product["key"] == "tshirt_superhero"


def test_fetch_product_for_theme_with_no_match_returns_none(pg_conn):
    assert fetch_product_for_theme(pg_conn, "not_a_real_theme") is None
