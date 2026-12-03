"""Idempotent SQL migration runner.

Applies every db/migrations/*.sql file not yet recorded in schema_migrations, in filename order,
each inside its own transaction. Re-running is a no-op for already-applied files.

Usage:
    python db/apply_migrations.py                 # applies to DATABASE_URL
    python db/apply_migrations.py --test           # applies to TEST_DATABASE_URL instead
    python db/apply_migrations.py --database-url postgresql://...
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict

MIGRATIONS_DIR = Path(__file__).parent / "migrations"

BOOTSTRAP_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    filename text PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
);
"""


def _load_dotenv() -> None:
    env_path = Path(__file__).parent.parent / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


def ensure_database_exists(database_url: str) -> None:
    """Create the target database if it doesn't exist yet (connects to the `postgres`
    maintenance database to issue CREATE DATABASE)."""
    info = conninfo_to_dict(database_url)
    dbname = info.pop("dbname")
    maint_url = psycopg.conninfo.make_conninfo(dbname="postgres", **info)
    with psycopg.connect(maint_url, autocommit=True) as conn:
        exists = conn.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (dbname,)
        ).fetchone()
        if not exists:
            print(f"Database {dbname!r} does not exist, creating it...")
            conn.execute(f'CREATE DATABASE "{dbname}"')


def pending_migrations(database_url: str) -> list[str]:
    """Filenames in db/migrations not yet recorded in schema_migrations, in the order they would be
    applied. Read-only: never creates the database or the bookkeeping table (a database without
    schema_migrations has every migration pending)."""
    with psycopg.connect(database_url, autocommit=True) as conn:
        exists = conn.execute("SELECT to_regclass('schema_migrations') IS NOT NULL AS e").fetchone()[0]
        applied = (
            {row[0] for row in conn.execute("SELECT filename FROM schema_migrations").fetchall()}
            if exists else set()
        )
    return sorted(p.name for p in MIGRATIONS_DIR.glob("*.sql") if p.name not in applied)


def apply_migrations(database_url: str) -> None:
    ensure_database_exists(database_url)
    with psycopg.connect(database_url, autocommit=True) as bootstrap_conn:
        bootstrap_conn.execute(BOOTSTRAP_SQL)

    pending = [MIGRATIONS_DIR / name for name in pending_migrations(database_url)]
    if not pending:
        print("No pending migrations.")
        return

    for path in pending:
        print(f"Applying {path.name} ...")
        sql = path.read_text()
        with psycopg.connect(database_url) as conn:
            with conn.transaction():
                conn.execute(sql)
                conn.execute(
                    "INSERT INTO schema_migrations (filename) VALUES (%s)", (path.name,)
                )
        print(f"Applied {path.name}")


def main() -> None:
    _load_dotenv()
    parser = argparse.ArgumentParser()
    parser.add_argument("--test", action="store_true", help="apply to TEST_DATABASE_URL only")
    parser.add_argument("--database-url", default=None)
    args = parser.parse_args()

    if args.database_url:
        apply_migrations(args.database_url)
    elif args.test:
        apply_migrations(os.environ["TEST_DATABASE_URL"])
    else:
        # Default: migrate both the dev and test databases so a fresh checkout is
        # ready for both `python -m pmo_agents.intake.cli` and `pytest` immediately.
        apply_migrations(os.environ["DATABASE_URL"])
        apply_migrations(os.environ["TEST_DATABASE_URL"])


if __name__ == "__main__":
    main()
