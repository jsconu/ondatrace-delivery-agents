from datetime import datetime, timedelta, timezone

from scripts.cleanup_rate_limit_attempts import cleanup_rate_limit_attempts


def _insert_attempt(conn, bucket: str, client_key: str, attempted_at: datetime) -> None:
    conn.execute(
        "INSERT INTO rate_limit_attempts (bucket, client_key, attempted_at) VALUES (%s, %s, %s)",
        (bucket, client_key, attempted_at),
    )


def test_cleanup_deletes_only_rows_older_than_the_retention_window(pg_conn):
    now = datetime.now(timezone.utc)
    _insert_attempt(pg_conn, "login", "1.2.3.4", now - timedelta(hours=3))  # stale -- deleted
    _insert_attempt(pg_conn, "signup", "5.6.7.8", now - timedelta(minutes=30))  # fresh -- kept

    deleted = cleanup_rate_limit_attempts(pg_conn)
    assert deleted == 1

    remaining = pg_conn.execute("SELECT bucket FROM rate_limit_attempts").fetchall()
    assert [r["bucket"] for r in remaining] == ["signup"]


def test_cleanup_is_a_no_op_when_nothing_is_stale(pg_conn):
    now = datetime.now(timezone.utc)
    _insert_attempt(pg_conn, "login", "1.2.3.4", now)

    deleted = cleanup_rate_limit_attempts(pg_conn)
    assert deleted == 0
