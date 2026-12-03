"""Production pre-deploy for the hosted Ondatrace environment.

Railway should run this on the WEB service before switching traffic to a new deployment. By default
it applies pending migrations; MIGRATIONS_MODE=check makes it refuse to deploy while any are pending
instead, for operators who want to review and apply every schema change by hand.
The worker also runs this hook, but always checks and never applies migrations.

It intentionally applies migrations only to DATABASE_URL (never TEST_DATABASE_URL). Pilot-specific
requirements such as SMTP, Sentry, and connector credentials are validated separately by
scripts/pilot_preflight.py before any external credentials are shared.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Railway invokes this as `python scripts/railway_predeploy.py`, which makes /app/scripts the
# first import path instead of the repository root. Add the root explicitly so sibling project
# modules resolve the same way they do under pytest/module execution.
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from db.apply_migrations import pending_migrations
from scripts.apply_production_migrations import main as apply_production_migrations

# MIGRATIONS_MODE=apply (the default) applies pending migrations as part of every web deploy.
# MIGRATIONS_MODE=check never touches the schema: a deploy with pending migrations fails, listing them,
# so an operator reviews and applies them deliberately first (python scripts/apply_production_migrations.py
# against the production DATABASE_URL, e.g. via `railway run`) and then redeploys.
MIGRATION_MODES = ("apply", "check")


def main() -> int:
    if not os.environ.get("DATABASE_URL"):
        print("[FAIL] DATABASE_URL is missing.")
        return 1

    # The web service is the only schema writer. A worker must check readiness even
    # if it inherits MIGRATIONS_MODE=apply from shared variables.
    worker = os.environ.get("SERVICE_ROLE", "web").strip().lower() == "worker"
    mode = "check" if worker else os.environ.get("MIGRATIONS_MODE", "apply").strip().lower()
    if mode not in MIGRATION_MODES:
        print(f"[FAIL] MIGRATIONS_MODE must be one of {MIGRATION_MODES}, got {mode!r}.")
        return 1

    if mode == "check":
        pending = pending_migrations(os.environ["DATABASE_URL"])
        if pending:
            print("[FAIL] Pending production migrations (MIGRATIONS_MODE=check, so none were applied):")
            for name in pending:
                print(f"  - {name}")
            if worker:
                print("Worker deployment blocked. Apply migrations through the web release, then deploy the worker again.")
            else:
                print("Review them, apply with `python scripts/apply_production_migrations.py`, then redeploy.")
            return 1
        print("Production migrations are current (MIGRATIONS_MODE=check).")
        return 0

    print("Applying production database migrations...")
    apply_production_migrations()
    print("Production migrations are current.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
