"""Operator CLI for webapp user accounts. No self-service signup is in scope -- an operator runs
this directly to create accounts and grant org access.

Usage:
    python -m webapp.cli create-user --email a@b.com --password secret --org-id <uuid> [--org-id <uuid> ...]
    python -m webapp.cli grant-org --email a@b.com --org-id <uuid>
    python -m webapp.cli grant-operator --email a@b.com
    python -m webapp.cli list-users
    python -m webapp.cli provision-pilot --name "Acme Pilot" --email lead@example.com [--password ...] [--free]
    python -m webapp.cli reset-user-password --email lead@example.com [--password ...]
    python -m webapp.cli reset-two-factor --email lead@example.com
    python -m webapp.cli export-org --org-id <uuid> --out acme-export.json
    python -m webapp.cli delete-org --org-id <uuid> --confirm-name "Acme Pilot"
    python -m webapp.cli provision-org --name "Acme Pilot" [--agent status --agent risk ...]
    python -m webapp.cli grant-entitlements --org-id <uuid> [--agent status --agent risk ...]
    python -m webapp.cli mark-pilot --org-id <uuid>
    python -m webapp.cli set-billing-exempt --org-id <uuid> --on   (or --off)
    python -m webapp.cli invoice-org --org-id <uuid> --price-id price_... [--billing-email ap@acme.com] [--days-until-due 30]
    python -m webapp.cli set-org-timezone --org-id <uuid> --timezone America/Denver
    python -m webapp.cli set-org-automation --org-id <uuid> --enable   (or --disable)
    python -m webapp.cli set-ai-limits [--org-id <uuid>] [--daily-calls N] [--monthly-budget USD | --no-budget]
    python -m webapp.cli set-write-back --org-id <uuid> --tool kantata --enable   (or --disable)
"""

from __future__ import annotations

import argparse
import json
import secrets

from pmo_agents.db import get_conn
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.observability import init_sentry
from webapp import queries
from webapp.auth import hash_password

# The entitlement-gated, billable agent set -- mirrors scripts/seed_billing_plans.py's
# BILLABLE_AGENT_NAMES and scripts/seed_demo.py's ENTITLED_AGENTS exactly. orchestrator and
# help_agent are deliberately excluded (neither is ever gated by @require_entitlement). Kept as
# its own copy here rather than importing from a scripts/ module, matching how those two already
# duplicate the same set independently rather than sharing one.
KNOWN_AGENT_NAMES = {
    "intake", "backlog_ba", "status", "risk", "comms", "portfolio",
    "retrospective", "digest", "task_updates", "project_signals",
}


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    create_user = subparsers.add_parser("create-user")
    create_user.add_argument("--email", required=True)
    create_user.add_argument("--password", required=True)
    create_user.add_argument("--org-id", required=True, action="append", dest="org_ids")

    grant_org = subparsers.add_parser("grant-org")
    grant_org.add_argument("--email", required=True)
    grant_org.add_argument("--org-id", required=True)

    grant_operator = subparsers.add_parser("grant-operator")
    grant_operator.add_argument("--email", required=True)

    subparsers.add_parser("list-users")

    provision_pilot = subparsers.add_parser(
        "provision-pilot",
        help="Creates an isolated design-partner org marked as a pilot, sets its monthly AI budget, and "
        "creates the first user (its Owner). The Owner picks agents in Stripe Checkout and enters the "
        "pilot promotion code there, so the pilot is free and turns into a paid subscription when the "
        "code runs out. --free skips billing instead and grants every agent. Automation stays OFF "
        "until explicitly enabled.",
    )
    provision_pilot.add_argument("--name", required=True)
    provision_pilot.add_argument("--email", required=True)
    provision_pilot.add_argument(
        "--password",
        help="Temporary password. Omit to generate a strong one and print it once.",
    )
    provision_pilot.add_argument(
        "--timezone", default="America/Denver",
        help="IANA timezone for scheduled work; automation is still disabled initially.",
    )
    provision_pilot.add_argument(
        "--monthly-budget", type=float,
        help="Monthly AI budget in dollars; background AI work stops when the org's last 30 days reach it. "
        "Strongly recommended for every pilot.",
    )
    provision_pilot.add_argument(
        "--role",
        choices=["ceo_founder", "svp_vp", "portfolio_manager", "project_manager", "team_member", "other", "skipped"],
        help="Optional first-login role. Omit to let the user answer the role question themselves.",
    )
    provision_pilot.add_argument(
        "--free", action="store_true",
        help="No checkout: billing-exempt with every agent granted (the old pilot setup).",
    )

    reset_password = subparsers.add_parser(
        "reset-user-password",
        help="Operator fallback for invite-only pilots when outbound reset email is unavailable.",
    )
    reset_password.add_argument("--email", required=True)
    reset_password.add_argument(
        "--password",
        help="New temporary password. Omit to generate a strong one and print it once.",
    )

    reset_two_factor = subparsers.add_parser(
        "reset-two-factor",
        help="Turns off someone's two-factor login when they've lost both their phone and their "
        "recovery codes. Confirm who they are another way first; they can turn it back on after.",
    )
    reset_two_factor.add_argument("--email", required=True)

    export_org = subparsers.add_parser(
        "export-org", help="Writes everything an organization owns to a JSON file, without connection secrets.",
    )
    export_org.add_argument("--org-id", required=True)
    export_org.add_argument("--out", required=True)

    delete_org = subparsers.add_parser(
        "delete-org",
        help="Deletes an organization and every row it owns, and its members who belong to no other "
        "organization. Irreversible: export first. --confirm-name must match the organization's name.",
    )
    delete_org.add_argument("--org-id", required=True)
    delete_org.add_argument("--confirm-name", required=True)

    provision_org = subparsers.add_parser(
        "provision-org",
        help="Creates a new org and grants it entitlements directly, for a real pilot user -- "
        "bypasses self-service signup/billing entirely (that flow requires real Stripe test-mode "
        "products and leaves an org with zero entitlements until a payment clears, which is the "
        "wrong fit for provisioning someone doing you a favor).",
    )
    provision_org.add_argument("--name", required=True)
    provision_org.add_argument(
        "--agent", action="append", dest="agent_names",
        help=f"Repeatable. One of {sorted(KNOWN_AGENT_NAMES)}. Omit to grant all of them.",
    )

    grant_entitlements = subparsers.add_parser(
        "grant-entitlements",
        help="Grants entitlements directly to an EXISTING org -- the same Stripe-bypass reasoning "
        "as provision-org, for an org that already signed up (self-service or otherwise) but has "
        "no way to actually buy an agent because Stripe isn't configured on this deployment yet.",
    )
    grant_entitlements.add_argument("--org-id", required=True)
    grant_entitlements.add_argument(
        "--agent", action="append", dest="agent_names",
        help=f"Repeatable. One of {sorted(KNOWN_AGENT_NAMES)}. Omit to grant all of them.",
    )

    mark_pilot = subparsers.add_parser(
        "mark-pilot",
        help="Marks an existing org as a pilot (pilot setup and measurement). It does not change "
        "billing: use set-billing-exempt for that.",
    )
    mark_pilot.add_argument("--org-id", required=True)

    billing_exempt = subparsers.add_parser(
        "set-billing-exempt",
        help="An exempt org never sees checkout and Stripe never changes its agents; grant them with "
        "grant-entitlements. For free access, or a customer billed by invoice (invoice-org). CLI-only.",
    )
    billing_exempt.add_argument("--org-id", required=True)
    exempt_switch = billing_exempt.add_mutually_exclusive_group(required=True)
    exempt_switch.add_argument("--on", dest="exempt", action="store_true")
    exempt_switch.add_argument("--off", dest="exempt", action="store_false")

    invoice_org = subparsers.add_parser(
        "invoice-org",
        help="Bills a billing-exempt org by Stripe invoice. A recurring Stripe Price starts a "
        "subscription that emails an invoice every period; a one-time Price sends a single invoice. "
        "Access never depends on payment. Create the Price in the Stripe Dashboard first.",
    )
    invoice_org.add_argument("--org-id", required=True)
    invoice_org.add_argument("--price-id", required=True)
    invoice_org.add_argument(
        "--billing-email", help="Who receives the invoices. Defaults to the org's first owner.",
    )
    invoice_org.add_argument("--days-until-due", type=int, default=30)

    set_timezone = subparsers.add_parser(
        "set-org-timezone",
        help="Sets the timezone the background worker's daily/weekly/monthly schedules run in for "
        "this org (an IANA name such as America/Denver). Defaults to UTC.",
    )
    set_timezone.add_argument("--org-id", required=True)
    set_timezone.add_argument("--timezone", required=True)

    set_automation = subparsers.add_parser(
        "set-org-automation",
        help="Turns the background worker on or off for this org. Orgs that existed before the "
        "worker's automation switch was introduced start OFF; this is how one is opted in.",
    )
    set_automation.add_argument("--org-id", required=True)
    enabled = set_automation.add_mutually_exclusive_group(required=True)
    enabled.add_argument("--enable", dest="automation_enabled", action="store_true")
    enabled.add_argument("--disable", dest="automation_enabled", action="store_false")

    set_ai_limits = subparsers.add_parser(
        "set-ai-limits",
        help="Sets an org's AI limits: the worker's daily call cap, and a monthly budget in dollars that "
        "stops the worker's AI work and alerts operators once the org's last 30 days reach it. Without --org-id, sets the default "
        "for every org that has no value of its own.",
    )
    set_ai_limits.add_argument("--org-id")
    set_ai_limits.add_argument("--daily-calls", type=int)
    budget = set_ai_limits.add_mutually_exclusive_group()
    budget.add_argument("--monthly-budget", type=float, help="dollars")
    budget.add_argument("--no-budget", action="store_true", help="remove the monthly budget")

    set_write_back = subparsers.add_parser(
        "set-write-back",
        help="Lets an org's members write approved changes back to one of its tools (e.g. kantata), or "
        "stops it. Off for every org and tool until switched on here.",
    )
    set_write_back.add_argument("--org-id", required=True)
    set_write_back.add_argument("--tool", required=True)
    write_enabled = set_write_back.add_mutually_exclusive_group(required=True)
    write_enabled.add_argument("--enable", dest="write_back_enabled", action="store_true")
    write_enabled.add_argument("--disable", dest="write_back_enabled", action="store_false")

    args = parser.parse_args()

    with get_conn() as conn:
        if args.command == "create-user":
            result = queries.create_user(conn, args.email, hash_password(args.password), args.org_ids)
        elif args.command == "grant-org":
            result = queries.grant_org_access(conn, args.email, args.org_id)
        elif args.command == "grant-operator":
            result = queries.grant_operator_access(conn, args.email)
        elif args.command == "list-users":
            result = queries.list_users(conn)
        elif args.command == "provision-pilot":
            temp_password = args.password or secrets.token_urlsafe(15)
            if len(temp_password) < 12:
                raise SystemExit("pilot temporary passwords must be at least 12 characters")
            org_id = queries.create_org(conn, args.name)
            if args.free:
                for agent_name in sorted(KNOWN_AGENT_NAMES):
                    grant_entitlement(conn, org_id, agent_name)
                queries.set_org_billing_exempt(conn, org_id, True)
            queries.mark_org_pilot(conn, org_id)
            queries.set_org_timezone(conn, org_id, args.timezone)
            if args.monthly_budget is not None:
                from pmo_agents.worker.limits import set_limits
                set_limits(conn, org_id, monthly_budget_usd=args.monthly_budget)
            user_result = queries.create_user(
                conn, args.email, hash_password(temp_password), [org_id]
            )
            if args.role:
                queries.set_user_role(conn, user_result["user_id"], args.role)
            result = {
                "org_id": org_id,
                "name": args.name,
                "email": args.email,
                "temporary_password": temp_password,
                "timezone": args.timezone,
                "automation_enabled": False,
                "pilot": True,
                "in_app_billing": (
                    "skipped (billing-exempt); every agent granted" if args.free else
                    "checkout: the Owner picks agents and enters the pilot promotion code"
                ),
                "monthly_ai_budget_usd": args.monthly_budget,
                "entitled_agents": sorted(KNOWN_AGENT_NAMES) if args.free else [],
                "next_step": "Share the login URL, email, and temporary password securely. Ask the user to "
                "change the temporary password from the logged-in header. "
                + ("" if args.free else
                   "Send the pilot promotion code separately; they enter it on the payment page. ")
                + "Enable automation only after the pilot user has connected/reviewed their sources."
                + ("" if args.monthly_budget is not None else
                   " No monthly AI budget was set, so this org's AI spend isn't capped; set one with "
                   "set-ai-limits --org-id " + org_id + " --monthly-budget <dollars>."),
            }
        elif args.command == "reset-user-password":
            temp_password = args.password or secrets.token_urlsafe(15)
            if len(temp_password) < 12:
                raise SystemExit("temporary passwords must be at least 12 characters")
            user = queries.get_user_by_email(conn, args.email)
            if user is None:
                raise SystemExit("user not found")
            queries.set_user_password(conn, user["id"], hash_password(temp_password))
            from webapp.auth import delete_all_sessions_for_user
            delete_all_sessions_for_user(conn, user["id"])
            result = {
                "email": args.email,
                "temporary_password": temp_password,
                "sessions_revoked": True,
            }
        elif args.command == "reset-two-factor":
            user = queries.get_user_by_email(conn, args.email)
            if user is None:
                raise SystemExit("user not found")
            from webapp import two_factor
            from webapp.auth import delete_all_sessions_for_user
            two_factor.disable(conn, str(user["id"]))
            delete_all_sessions_for_user(conn, user["id"])
            result = {"email": args.email, "two_factor": "off", "sessions_revoked": True}
        elif args.command == "export-org":
            from pmo_agents.pilot_exit import export_org
            data = export_org(conn, args.org_id)
            with open(args.out, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, default=str)
            result = {"written": args.out, "tables": {k: len(v) for k, v in data["tables"].items()},
                      "members": len(data["members"])}
        elif args.command == "delete-org":
            from pmo_agents.pilot_exit import delete_org
            org = conn.execute("SELECT name FROM orgs WHERE id = %s", (args.org_id,)).fetchone()
            if org is None:
                raise SystemExit("organization not found")
            if org["name"] != args.confirm_name:
                raise SystemExit(f"--confirm-name doesn't match the organization's name ({org['name']!r}); nothing deleted")
            result = delete_org(conn, args.org_id)
            if result["left_over"]:
                raise SystemExit(f"rows still left after delete, rolled back: {result['left_over']}")
        elif args.command == "provision-org":
            agent_names = set(args.agent_names) if args.agent_names else set(KNOWN_AGENT_NAMES)
            unknown = agent_names - KNOWN_AGENT_NAMES
            if unknown:
                raise SystemExit(
                    f"unknown agent name(s): {sorted(unknown)}. Expected a subset of "
                    f"{sorted(KNOWN_AGENT_NAMES)}."
                )
            org_id = queries.create_org(conn, args.name)
            for agent_name in sorted(agent_names):
                grant_entitlement(conn, org_id, agent_name)
            result = {"org_id": org_id, "name": args.name, "entitled_agents": sorted(agent_names)}
        elif args.command == "grant-entitlements":
            agent_names = set(args.agent_names) if args.agent_names else set(KNOWN_AGENT_NAMES)
            unknown = agent_names - KNOWN_AGENT_NAMES
            if unknown:
                raise SystemExit(
                    f"unknown agent name(s): {sorted(unknown)}. Expected a subset of "
                    f"{sorted(KNOWN_AGENT_NAMES)}."
                )
            for agent_name in sorted(agent_names):
                grant_entitlement(conn, args.org_id, agent_name)
            result = {"org_id": args.org_id, "entitled_agents": sorted(agent_names)}
        elif args.command == "mark-pilot":
            result = queries.mark_org_pilot(conn, args.org_id)
        elif args.command == "set-billing-exempt":
            try:
                result = queries.set_org_billing_exempt(conn, args.org_id, args.exempt)
            except ValueError as exc:
                raise SystemExit(str(exc)) from None
        elif args.command == "invoice-org":
            from pmo_agents.billing.invoice_billing import start_invoice_billing
            from pmo_agents.billing.stripe_client import RealStripeClient
            try:
                result = start_invoice_billing(
                    conn, RealStripeClient(), args.org_id, args.price_id,
                    billing_email=args.billing_email, days_until_due=args.days_until_due,
                )
            except ValueError as exc:
                raise SystemExit(str(exc)) from None
        elif args.command == "set-org-timezone":
            result = queries.set_org_timezone(conn, args.org_id, args.timezone)
        elif args.command == "set-write-back":
            from pmo_agents.write_back import set_write_back as _set_write_back
            if not conn.execute("SELECT 1 FROM orgs WHERE id = %s", (args.org_id,)).fetchone():
                raise SystemExit("no such organization")
            _set_write_back(conn, args.org_id, args.tool.strip().lower(), args.write_back_enabled)
            result = {"org_id": args.org_id, "tool": args.tool.strip().lower(),
                      "write_back_enabled": args.write_back_enabled}
        elif args.command == "set-org-automation":
            result = queries.set_org_automation(conn, args.org_id, args.automation_enabled)
        elif args.command == "set-ai-limits":
            from pmo_agents.worker.limits import set_limits
            if args.org_id and not conn.execute("SELECT 1 FROM orgs WHERE id = %s", (args.org_id,)).fetchone():
                raise SystemExit("no such organization")
            if args.daily_calls is None and args.monthly_budget is None and not args.no_budget:
                raise SystemExit("give --daily-calls, --monthly-budget or --no-budget")
            # Zero-dollar budgets are reserved for automatic Lite provisioning and
            # subscription downgrades; the general-purpose operator CLI retains
            # its existing requirement for a positive budget.
            if args.monthly_budget is not None and args.monthly_budget <= 0:
                raise SystemExit("the monthly budget must be more than $0")
            try:
                stored = set_limits(conn, args.org_id, args.daily_calls, args.monthly_budget, args.no_budget)
            except ValueError as exc:
                raise SystemExit(str(exc)) from None
            result = {"org_id": args.org_id or "default", "limits": stored}
        conn.commit()

    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    init_sentry("cli:webapp")
    main()
