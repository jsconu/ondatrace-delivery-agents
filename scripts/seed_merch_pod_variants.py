"""Seeds merch_products.pod_variant_id from a local merch_pod_variants.json -- gitignored, since
real Printful catalog variant ids are environment-specific (test vs. live catalogs) and can't be
hardcoded in Python source. Copy merch_pod_variants.json.example to merch_pod_variants.json first
and fill in real variant ids from your own Printful account (Dashboard -> Store -> Products, or the
Printful API's own catalog endpoint) -- mirrors scripts/seed_billing_plans.py's exact split between
a committed .example and a gitignored real file.

Usage:
    python scripts/seed_merch_pod_variants.py
"""

from __future__ import annotations

import json
from pathlib import Path

from pmo_agents.db import get_conn
from pmo_agents.merch.catalog import MERCH_CATALOG, _ensure_merch_catalog
from pmo_agents.observability import init_sentry

_VARIANTS_FILE = Path(__file__).parent / "merch_pod_variants.json"

_KNOWN_PRODUCT_KEYS = {p["key"] for p in MERCH_CATALOG}


def main() -> None:
    if not _VARIANTS_FILE.exists():
        raise SystemExit(
            f"{_VARIANTS_FILE} not found -- copy merch_pod_variants.json.example to "
            "merch_pod_variants.json and fill in real Printful catalog variant ids first."
        )

    data = json.loads(_VARIANTS_FILE.read_text())
    unknown = {v["product_key"] for v in data["variants"]} - _KNOWN_PRODUCT_KEYS
    if unknown:
        raise SystemExit(
            f"merch_pod_variants.json names product key(s) that aren't in MERCH_CATALOG: "
            f"{sorted(unknown)}. Expected a subset of {sorted(_KNOWN_PRODUCT_KEYS)} -- fix the "
            "file, or update src/pmo_agents/merch/catalog.py if a new product was genuinely added."
        )

    with get_conn() as conn:
        _ensure_merch_catalog(conn)  # the catalog rows must exist before this UPDATE can match any
        for variant in data["variants"]:
            conn.execute(
                "UPDATE merch_products SET pod_variant_id = %(pod_variant_id)s WHERE key = %(product_key)s",
                variant,
            )
        conn.commit()

    print(f"Seeded {len(data['variants'])} Printful variant id(s).")


if __name__ == "__main__":
    init_sentry("script:seed_merch_pod_variants")
    main()
