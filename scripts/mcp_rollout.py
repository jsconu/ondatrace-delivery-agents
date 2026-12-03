"""Enable, change or switch off assistant (MCP) access for one named customer organization.

While the global `mcp` pilot switch is paused, only organizations enabled here may connect an assistant
(pmo_agents/mcp_rollout.py). Reading is on first; suggestions are a separate flag. Every change is logged with
who made it. Run against the production database only with explicit approval, the same as a migration.

Usage:
    python -m scripts.mcp_rollout list
    python -m scripts.mcp_rollout enable <org-id> --by you@example.com [--allow-suggest] [--days 30]
                                         [--user person@customer.com ...] [--note "pilot cohort 1"]
    python -m scripts.mcp_rollout disable <org-id> --by you@example.com [--revoke-grants] [--reason "..."]
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone

from pmo_agents import mcp_rollout
from pmo_agents.db import get_conn
from pmo_agents.observability import init_sentry


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    enable = sub.add_parser("enable")
    enable.add_argument("org_id")
    enable.add_argument("--by", required=True, help="Who is making this change (your email).")
    enable.add_argument("--allow-suggest", action="store_true")
    enable.add_argument("--days", type=int, default=0, help="Switch off automatically after this many days.")
    enable.add_argument("--user", action="append", default=[], help="Limit to this member's email; repeatable.")
    enable.add_argument("--note", default="")
    disable = sub.add_parser("disable")
    disable.add_argument("org_id")
    disable.add_argument("--by", required=True)
    disable.add_argument("--revoke-grants", action="store_true", help="Also end every assistant connection.")
    disable.add_argument("--reason", default="")
    args = parser.parse_args(argv)

    with get_conn() as conn:
        if args.command == "list":
            for r in mcp_rollout.list_rollout(conn):
                print(f"{r['org_id']}  {r['org_name']:<30} {'ACTIVE' if r['active'] else 'off':<7} "
                      f"{'suggest' if r['allow_suggest'] else 'read-only':<10} connections={r['live_grants']} by={r['enabled_by']}")
        elif args.command == "enable":
            designated = None
            if args.user:
                rows = conn.execute(
                    "SELECT u.id, lower(u.email) AS email FROM users u JOIN user_orgs uo ON uo.user_id = u.id "
                    "WHERE uo.org_id = %s AND lower(u.email) = ANY(%s)",
                    (args.org_id, [e.lower() for e in args.user])).fetchall()
                if len(rows) != len({e.lower() for e in args.user}):
                    print("Every --user must be a member of that organization.")
                    return 1
                designated = [str(r["id"]) for r in rows]
            expires = datetime.now(timezone.utc) + timedelta(days=args.days) if args.days > 0 else None
            row = mcp_rollout.enable_org(conn, args.org_id, args.by, allow_suggest=args.allow_suggest, note=args.note,
                                         expires_at=expires, allowed_user_ids=designated)
            print(f"Enabled. Suggestions {'allowed' if row['allow_suggest'] else 'not allowed (read only)'}.")
        else:
            changed = mcp_rollout.disable_org(conn, args.org_id, args.by, reason=args.reason, revoke_grants=args.revoke_grants)
            print("Disabled." if changed else "That organization was not enabled.")
        conn.commit()
    return 0


if __name__ == "__main__":
    init_sentry("script:mcp_rollout")
    raise SystemExit(main())
