"""Explicit, additive production-safe sample workspace for an EXISTING account.

Run: python scripts/seed_account_demo.py --email someone@example.com --apply
Never changes passwords, real workspaces, integrations or global settings.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from pmo_agents.account_demo import seed
from pmo_agents.db import get_conn


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email",required=True)
    parser.add_argument("--apply",action="store_true",help="Explicitly create sample data.")
    args = parser.parse_args()
    if not args.apply:
        parser.error("No changes made. Use --apply to create an isolated demo workspace.")
    with get_conn() as conn:
        result = seed(conn,args.email)
        conn.commit()
        # Read back after commit; a log entry proves durable rows, not just staged writes.
        from pmo_agents.account_demo import inspect
        result = inspect(conn,result["org_id"],reused=result["reused"])
    print("ACCOUNT_DEMO_VERIFIED " + json.dumps(result),flush=True)


if __name__ == "__main__":
    main()
