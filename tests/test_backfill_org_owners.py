from datetime import datetime, timedelta, timezone

from webapp import queries as webapp_queries
from webapp.auth import hash_password

from scripts.backfill_org_owners import backfill_org_owners


def _promoted_pairs(promoted: list[dict]) -> set[tuple[str, str]]:
    return {(row["org_id"], row["user_id"]) for row in promoted}


def test_backfill_promotes_the_earliest_member_of_an_ownerless_org(pg_conn, org_id):
    first = webapp_queries.create_user(pg_conn, "first@example.com", hash_password("pw"), [])
    second = webapp_queries.create_user(pg_conn, "second@example.com", hash_password("pw"), [])
    # Explicit, distinct created_at values -- Postgres's now() is stable for the whole
    # transaction, so two raw inserts in the same test would otherwise land on an identical
    # timestamp and fall through to backfill_org_owners' own user_id tie-break instead of a real
    # chronological "earliest" (this codebase's own established practice for exactly this case).
    now = datetime.now(timezone.utc)
    pg_conn.execute(
        "INSERT INTO user_orgs (user_id, org_id, created_at) VALUES (%s, %s, %s)",
        (first["user_id"], org_id, now),
    )
    pg_conn.execute(
        "INSERT INTO user_orgs (user_id, org_id, created_at) VALUES (%s, %s, %s)",
        (second["user_id"], org_id, now + timedelta(minutes=1)),
    )

    promoted = backfill_org_owners(pg_conn)
    assert (org_id, first["user_id"]) in _promoted_pairs(promoted)

    row = pg_conn.execute(
        "SELECT is_owner FROM user_orgs WHERE org_id = %s AND user_id = %s", (org_id, first["user_id"]),
    ).fetchone()
    assert row["is_owner"] is True
    row2 = pg_conn.execute(
        "SELECT is_owner FROM user_orgs WHERE org_id = %s AND user_id = %s", (org_id, second["user_id"]),
    ).fetchone()
    assert row2["is_owner"] is False


def test_backfill_leaves_an_org_that_already_has_an_owner_untouched(pg_conn, org_id):
    user = webapp_queries.create_user(pg_conn, "already@example.com", hash_password("pw"), [org_id])
    row_before = pg_conn.execute(
        "SELECT is_owner FROM user_orgs WHERE org_id = %s AND user_id = %s", (org_id, user["user_id"]),
    ).fetchone()
    assert row_before["is_owner"] is True  # create_user's own owner-fallback already handled this

    promoted = backfill_org_owners(pg_conn)
    assert org_id not in {row["org_id"] for row in promoted}


def test_backfill_is_idempotent_on_a_second_run(pg_conn, org_id):
    first = webapp_queries.create_user(pg_conn, "solo@example.com", hash_password("pw"), [])
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (first["user_id"], org_id))

    backfill_org_owners(pg_conn)
    second_run = backfill_org_owners(pg_conn)
    assert org_id not in {row["org_id"] for row in second_run}
