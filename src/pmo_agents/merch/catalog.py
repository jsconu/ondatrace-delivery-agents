"""The merchandise catalog. Self-seeding (mirrors gamification/badges.py::_ensure_badge_catalog
exactly) -- MERCH_CATALOG is the single source of truth for name/theme/price, upserted on every
call rather than needing a separate setup script to run first.

pod_variant_id (the print-on-demand vendor's own catalog variant id for this exact product) is
deliberately NOT seeded here -- it's a real, per-environment secret-adjacent value (test-mode vs.
live-mode Printful catalogs differ) filled in separately by scripts/seed_merch_pod_variants.py,
reading from a gitignored scripts/merch_pod_variants.json (a committed .example shows the shape) --
the exact same split this codebase already uses for Stripe price ids (billing_plans.json).
"""

from __future__ import annotations

MERCH_CATALOG = [
    {"key": "tshirt_robot", "name": "Robot Mode T-Shirt", "theme": "robot", "price_cents": 2500},
    {"key": "tshirt_action_figure", "name": "Action Hero Mode T-Shirt", "theme": "action_figure", "price_cents": 2500},
    {"key": "tshirt_arcade", "name": "Arcade Mode T-Shirt", "theme": "arcade", "price_cents": 2500},
    {"key": "tshirt_superhero", "name": "Superhero Mode T-Shirt", "theme": "superhero", "price_cents": 2500},
    {"key": "tshirt_fantasy", "name": "Wizard Mode T-Shirt", "theme": "fantasy", "price_cents": 2500},
    {"key": "tshirt_pop_star", "name": "Pop Star Mode T-Shirt", "theme": "pop_star", "price_cents": 2500},
    {"key": "tshirt_philosopher", "name": "Philosopher Mode T-Shirt", "theme": "philosopher", "price_cents": 2500},
    {"key": "mug_logo", "name": "pmo-agents Logo Mug", "theme": None, "price_cents": 1500},
]


def _ensure_merch_catalog(conn) -> None:
    for p in MERCH_CATALOG:
        conn.execute(
            "INSERT INTO merch_products (key, name, theme, price_cents) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (key) DO UPDATE SET name = EXCLUDED.name, theme = EXCLUDED.theme, "
            "price_cents = EXCLUDED.price_cents",
            (p["key"], p["name"], p["theme"], p["price_cents"]),
        )


def fetch_all_products(conn) -> list[dict]:
    _ensure_merch_catalog(conn)
    rows = conn.execute("SELECT * FROM merch_products ORDER BY theme NULLS LAST, name").fetchall()
    return [dict(r) for r in rows]


def fetch_product(conn, product_key: str) -> dict | None:
    _ensure_merch_catalog(conn)
    row = conn.execute("SELECT * FROM merch_products WHERE key = %s", (product_key,)).fetchone()
    return dict(row) if row is not None else None


def fetch_product_for_theme(conn, theme: str) -> dict | None:
    """The one flagship item for a given gamification theme -- used to decide what a user gets to
    claim free the first time they win that theme's level. None for a theme with no matching
    product (e.g. "robot", Level 1's theme, which never needs winning a quest -- see
    win_quest/get_or_assign_theme's own level <= 1 special-casing)."""
    _ensure_merch_catalog(conn)
    row = conn.execute("SELECT * FROM merch_products WHERE theme = %s LIMIT 1", (theme,)).fetchone()
    return dict(row) if row is not None else None
