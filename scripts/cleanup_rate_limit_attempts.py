"""Deletes rate_limit_attempts rows old enough that no configured bucket's window could still be
counting them (the largest window in use today is signup's 1 hour, webapp/rate_limit.py) -- meant
to run periodically via the OS's own scheduler, the same "no in-process scheduler, CLI-driven"
precedent already established by scripts/enforce_legacy_billing_grace_period.py and
scripts/backfill_org_owners.py. A missed run is harmless (the table just grows a little larger;
correctness of the rate limit itself never depends on this having run) -- a performance concern,
never a security one.

Usage:
    python -m scripts.cleanup_rate_limit_attempts
"""

from __future__ import annotations

from pmo_agents.db import get_conn
from pmo_agents.maintenance import cleanup_rate_limit_attempts
from pmo_agents.observability import init_sentry


def main() -> None:
    with get_conn() as conn:
        deleted = cleanup_rate_limit_attempts(conn)
        conn.commit()
    print(f"Deleted {deleted} stale rate_limit_attempts row(s).")


if __name__ == "__main__":
    init_sentry("script:cleanup_rate_limit_attempts")
    main()
