"""Apply Ondatrace migrations to the production DATABASE_URL only.

Designed for Railway pre-deploy hooks. Unlike db/apply_migrations.py's local-development default,
this never expects TEST_DATABASE_URL and never attempts to create/migrate a second database.
"""

from __future__ import annotations

import os

from db.apply_migrations import apply_migrations


def main() -> None:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise SystemExit("DATABASE_URL is required")
    apply_migrations(database_url)


if __name__ == "__main__":
    main()
