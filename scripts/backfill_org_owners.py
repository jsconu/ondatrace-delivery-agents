"""One-time backfill for orgs whose membership predates real per-org roles (`user_orgs.is_owner`,
migration 046). Every grant made AFTER that migration already gets a real Owner automatically
(webapp/queries/members.py::_add_user_to_org_with_owner_fallback, wired into create_user/grant_org_access)
-- this script only ever needs to run once, for orgs that already existed before then.

For every org with zero `is_owner = true` rows: promotes the earliest member (by user_orgs.
created_at, ties broken by user_id for determinism) to Owner. Idempotent -- an org that already
has an Owner (including one this script already promoted) is left untouched on a re-run.

Usage:
    python scripts/backfill_org_owners.py
"""

from __future__ import annotations

from pmo_agents.db import get_conn
from pmo_agents.observability import init_sentry


def backfill_org_owners(conn) -> list[dict]:
    """Core logic, extracted so tests can call it directly against pg_conn. Returns the list of
    {"org_id", "user_id"} rows promoted."""
    ownerless_orgs = conn.execute(
        "SELECT DISTINCT org_id FROM user_orgs uo WHERE NOT EXISTS ("
        "SELECT 1 FROM user_orgs uo2 WHERE uo2.org_id = uo.org_id AND uo2.is_owner = true)"
    ).fetchall()

    promoted = []
    for row in ownerless_orgs:
        earliest = conn.execute(
            "SELECT user_id FROM user_orgs WHERE org_id = %s ORDER BY created_at, user_id LIMIT 1",
            (row["org_id"],),
        ).fetchone()
        conn.execute(
            "UPDATE user_orgs SET is_owner = true WHERE org_id = %s AND user_id = %s",
            (row["org_id"], earliest["user_id"]),
        )
        promoted.append({"org_id": str(row["org_id"]), "user_id": str(earliest["user_id"])})

    return promoted


def main() -> None:
    with get_conn() as conn:
        promoted = backfill_org_owners(conn)
        conn.commit()

    for row in promoted:
        print(f"Org {row['org_id']}: promoted user {row['user_id']} to Owner.")
    print(f"Done. {len(promoted)} org(s) backfilled with a real Owner.")


if __name__ == "__main__":
    init_sentry("script:backfill_org_owners")
    main()
