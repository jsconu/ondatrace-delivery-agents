"""Run the Lite to Team upgrade against real Stripe TEST mode, entirely on this machine (issue #129).

No staging environment and no public address: the app runs on localhost against its own local
database, and this script fetches the events Stripe recorded and delivers them to the local
webhook, signed the way Stripe signs them (the same job as `stripe listen`).

It never touches production and refuses anything that is not test mode:
  * the Stripe key must start with sk_test_ or rk_test_
  * the database must be on localhost
  * events are delivered only to localhost

Setup, once: put your Stripe TEST secret key in `.env.stripe-test` in the repository root
(gitignored), as one line:

    STRIPE_SECRET_KEY=sk_test_...

Then, each in its own terminal (or let Claude run them):

    python scripts/lite_stripe_local_run.py prepare     # local database, test prices, run settings
    python scripts/lite_stripe_local_run.py serve       # the app on http://localhost:8010
    python scripts/lite_stripe_local_run.py forward     # delivers Stripe's test events to it

While walking through (docs/implementation/lite-stripe-test-run.md has the steps):

    python scripts/lite_stripe_local_run.py verify-link --email you+lite@example.com
    python scripts/lite_stripe_local_run.py status --email you+lite@example.com
    python scripts/lite_stripe_local_run.py cancel --email you+lite@example.com
    python scripts/lite_stripe_local_run.py replay-last   # sends the newest event a second time
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent.parent
KEY_FILE = ROOT / ".env.stripe-test"
STATE_DIR = ROOT / ".lite-run"
STATE_FILE = STATE_DIR / "state.json"
RUN_DB = "pmo_lite_run"
PORT = 8010
BASE_URL = f"http://localhost:{PORT}"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
TIERS = {"small": 49, "medium": 99, "solo": 19}  # Team, PMO, Solo (decided 2026-11-16)
# Generic SaaS (business use): the tax code Stripe needs on the product for Managed Payments.
SAAS_TAX_CODE = "txcd_10103001"


def fail(message: str) -> "None":
    print(f"STOP: {message}")
    sys.exit(1)


def read_key() -> str:
    if not KEY_FILE.exists():
        fail(f"{KEY_FILE.name} not found. Create it with one line: STRIPE_SECRET_KEY=sk_test_...")
    key = ""
    for line in KEY_FILE.read_text(encoding="utf-8").splitlines():
        name, _, value = line.partition("=")
        if name.strip() == "STRIPE_SECRET_KEY":
            key = value.strip().strip('"').strip("'")
    if not key.startswith(("sk_test_", "rk_test_")):
        fail("the key in .env.stripe-test is not a Stripe TEST key (it must start with sk_test_ or "
             "rk_test_). Live keys are never used here.")
    return key


def stripe_client(key: str):
    import stripe
    return stripe.StripeClient(key)


def load_state() -> dict:
    return json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.exists() else {}


def save_state(state: dict) -> None:
    STATE_DIR.mkdir(exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2, default=str), encoding="utf-8")


def run_database_url() -> str:
    """The local development database's address with the run's own database name."""
    sys.path.insert(0, str(ROOT / "src"))
    from pmo_agents.config import settings
    parts = urlsplit(settings.database_url)
    if parts.hostname not in LOCAL_HOSTS:
        fail("DATABASE_URL does not point at localhost. This run only uses a local database.")
    return urlunsplit(parts._replace(path=f"/{RUN_DB}"))


def connect(url: str | None = None):
    import psycopg
    from psycopg.rows import dict_row
    return psycopg.connect(url or run_database_url(), row_factory=dict_row, autocommit=True)


# --- prepare ----------------------------------------------------------------------------------

def prepare(args) -> None:
    url = run_database_url()
    sys.path.insert(0, str(ROOT / "src"))
    from pmo_agents.config import settings
    with connect(settings.database_url) as admin:
        if admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (RUN_DB,)).fetchone() is None:
            admin.execute(f'CREATE DATABASE "{RUN_DB}"')
            print(f"Created local database {RUN_DB}.")
    subprocess.run([sys.executable, "db/apply_migrations.py", "--database-url", url], cwd=ROOT, check=True)
    if args.without_stripe:
        print("Local database is ready. Stripe was skipped: checkout will not work until `prepare` "
              "is run again with a test key.")
        return

    client = stripe_client(read_key())
    state = load_state()
    prices = state.get("prices", {})
    for tier, dollars in TIERS.items():
        lookup = f"ondatrace_test_plan_{tier}"
        found = client.v1.prices.list(params={"lookup_keys": [lookup], "active": True, "limit": 1}).data
        if found:
            prices[tier] = found[0].id
            continue
        product = state.get("product")
        if not product:
            product = client.v1.products.create(params={
                "name": "Ondatrace plans (local test run)", "tax_code": SAAS_TAX_CODE,
            }).id
            state["product"] = product
        prices[tier] = client.v1.prices.create(params={
            "product": product, "currency": "usd", "unit_amount": dollars * 100,
            "recurring": {"interval": "month"}, "lookup_key": lookup,
        }).id
        print(f"Created test price for {tier}: ${dollars} a month.")
    state["prices"] = prices
    state.setdefault("webhook_secret", "whsec_local_" + secrets.token_hex(24))
    state.setdefault("forward_from", int(time.time()))
    state.setdefault("forwarded", [])
    save_state(state)
    print("Ready. Test prices and run settings are saved in .lite-run/ (gitignored).")
    print("Next: `serve` in one terminal and `forward` in another.")


# --- serve ------------------------------------------------------------------------------------

def run_env(without_stripe: bool = False) -> dict:
    if without_stripe:
        # Placeholder prices so the upgrade page shows; the Checkout click itself will fail.
        key, state = "", {"webhook_secret": "", "prices": {t: f"price_rehearsal_{t}" for t in TIERS}}
    else:
        key, state = read_key(), load_state()
        if not all(state.get("prices", {}).get(tier) for tier in TIERS):
            fail("run `prepare` to configure the current Solo, Team and PMO test prices.")
    env = dict(os.environ)
    env.update({
        "DATABASE_URL": run_database_url(),
        "APP_ENV": "local",
        "APP_BASE_URL": BASE_URL,
        "STRIPE_SECRET_KEY": key,
        "STRIPE_WEBHOOK_SECRET": state["webhook_secret"],
        "STRIPE_PRICE_AGENT_SMALL": state["prices"]["small"],
        "STRIPE_PRICE_AGENT_MEDIUM": state["prices"]["medium"],
        "STRIPE_PRICE_SOLO": state["prices"]["solo"],
        "SIGNUP_LITE_ENABLED": "true",
        "SIGNUP_ENABLED": "false",
        "MCP_LITE_ACCESS_ENABLED": "true",
        "REQUIRE_MFA": "false",
        "SERVER_AI_ENABLED": "false",   # no AI spend
        "WORKER_ENABLED": "false",
        "ANTHROPIC_API_KEY": "",
        "SENTRY_DSN": "",
    })
    return env


def serve(args) -> None:
    env = run_env(args.without_stripe)
    print(f"Ondatrace (Lite test run) on {BASE_URL}  database={RUN_DB}  "
          f"Stripe={'off' if args.without_stripe else 'test mode'}")
    sys.exit(subprocess.call(
        [sys.executable, "-m", "uvicorn", "webapp.main:app", "--port", str(PORT)], cwd=ROOT, env=env,
    ))


# --- forward ----------------------------------------------------------------------------------

def signed_headers(payload: bytes, secret: str) -> dict:
    stamp = int(time.time())
    digest = hmac.new(secret.encode(), f"{stamp}.".encode() + payload, hashlib.sha256).hexdigest()
    return {"Stripe-Signature": f"t={stamp},v1={digest}", "Content-Type": "application/json"}


def deliver(event: dict, secret: str) -> tuple[int, str]:
    payload = json.dumps(event, default=str).encode()  # Decimal amounts travel as strings, as on the wire
    request = urllib.request.Request(
        f"{BASE_URL}/webhooks/stripe", data=payload, headers=signed_headers(payload, secret), method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read().decode()[:200]
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()[:200]
    except OSError as error:
        return 0, str(error)


def new_events(client, state: dict) -> list[dict]:
    seen = set(state.get("forwarded", []))
    page = client.v1.events.list(params={"created": {"gte": state["forward_from"]}, "limit": 100})
    events = [e.to_dict() for e in page.auto_paging_iter() if e.id not in seen]
    return sorted(events, key=lambda e: (e["created"], e["id"]))


def forward(args) -> None:
    client = stripe_client(read_key())
    state = load_state()
    if "webhook_secret" not in state:
        fail("run `prepare` first.")
    print(f"Delivering Stripe test events to {BASE_URL}/webhooks/stripe. Ctrl+C to stop.")
    while True:
        for event in new_events(client, state):
            status, body = deliver(event, state["webhook_secret"])
            print(f"{time.strftime('%H:%M:%S')}  {event['type']:<45} {event['id']}  -> {status} {body}")
            if not 200 <= status < 300:
                print("    Delivery was not accepted. Keeping this event pending for retry.")
                break
            state["forwarded"].append(event["id"])
            state["last_event"] = event
            save_state(state)
        if args.once:
            return
        time.sleep(2)


def replay_last(_args) -> None:
    state = load_state()
    if "last_event" not in state:
        fail("nothing has been delivered yet.")
    status, body = deliver(state["last_event"], state["webhook_secret"])
    print(f"Sent {state['last_event']['type']} again -> {status} {body}")
    print("Expected: 200 and 'already processed'.")


# --- helpers for the walkthrough --------------------------------------------------------------

def _user_and_org(conn, email: str) -> dict:
    row = conn.execute(
        "SELECT u.id AS user_id, u.email_verified_at, o.id AS org_id, o.name, o.stripe_customer_id, "
        "o.stripe_subscription_id, o.plan_tier, o.automation_enabled "
        "FROM users u JOIN user_orgs uo ON uo.user_id = u.id JOIN orgs o ON o.id = uo.org_id "
        "WHERE lower(u.email) = lower(%s) AND uo.is_owner ORDER BY uo.created_at LIMIT 1", (email,),
    ).fetchone()
    if row is None:
        fail(f"no account with the email {email} in the run database. Sign up at {BASE_URL}/signup first.")
    return row


def verify_link(args) -> None:
    """Local runs send no email, so this makes a fresh confirmation link the same way the app does."""
    sys.path.insert(0, str(ROOT))
    from datetime import datetime, timedelta, timezone
    from webapp.auth import _token_digest
    with connect() as conn:
        row = _user_and_org(conn, args.email)
        token = secrets.token_urlsafe(32)
        conn.execute(
            "INSERT INTO email_verification_tokens (token, user_id, expires_at) VALUES (%s, %s, %s)",
            (_token_digest(token), row["user_id"], datetime.now(timezone.utc) + timedelta(hours=24)),
        )
    print(f"{BASE_URL}/verify-email#token={token}")


def status(args) -> None:
    sys.path.insert(0, str(ROOT / "src"))
    with connect() as conn:
        row = _user_and_org(conn, args.email)
        org_id = str(row["org_id"])
        plan = conn.execute("SELECT plan FROM org_account_plans WHERE org_id = %s", (org_id,)).fetchone()
        agents = conn.execute(
            "SELECT count(*) AS n FROM org_entitlements WHERE org_id = %s AND enabled", (org_id,)
        ).fetchone()["n"]
        projects = conn.execute(
            "SELECT count(*) AS n FROM projects WHERE org_id = %s AND status <> 'closed'", (org_id,)
        ).fetchone()["n"]
        events = conn.execute("SELECT count(*) AS n FROM stripe_webhook_events").fetchone()["n"] \
            if conn.execute("SELECT to_regclass('stripe_webhook_events') AS t").fetchone()["t"] else "?"
        from pmo_agents.worker.limits import monthly_budget_usd
        budget = monthly_budget_usd(conn, org_id)
    stripe_status = "none"
    if row["stripe_subscription_id"]:
        stripe_status = stripe_client(read_key()).v1.subscriptions.retrieve(row["stripe_subscription_id"]).status
    print(f"Team:                 {row['name']}")
    print(f"Email confirmed:      {'yes' if row['email_verified_at'] else 'no'}")
    print(f"Plan in Ondatrace:    {plan['plan'] if plan else 'none yet'}")
    print(f"Team size tier:       {row['plan_tier'] or 'none'}")
    print(f"Paid agents on:       {agents}")
    print(f"Monthly AI budget:    {budget}")
    print(f"Automation on:        {'yes' if row['automation_enabled'] else 'no'}")
    print(f"Active projects:      {projects}")
    print(f"Stripe customer:      {'yes' if row['stripe_customer_id'] else 'no'}")
    print(f"Stripe subscription:  {stripe_status}")
    print(f"Webhook events saved: {events}")


def cancel(args) -> None:
    """Cancels the test subscription at once, as if the owner cancelled and the period ended."""
    with connect() as conn:
        row = _user_and_org(conn, args.email)
    if not row["stripe_subscription_id"]:
        fail("this account has no Stripe subscription.")
    stripe_client(read_key()).v1.subscriptions.cancel(row["stripe_subscription_id"])
    print("Cancelled in Stripe test mode. `forward` delivers the event; then run `status`.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, function in (("prepare", prepare), ("serve", serve)):
        sub = commands.add_parser(name)
        sub.add_argument("--without-stripe", action="store_true",
                         help="everything except Stripe, to rehearse sign-up and Lite before the key exists")
        sub.set_defaults(run=function)
    forward_parser = commands.add_parser("forward")
    forward_parser.add_argument("--once", action="store_true", help="deliver what is waiting, then exit")
    forward_parser.set_defaults(run=forward)
    commands.add_parser("replay-last").set_defaults(run=replay_last)
    for name, function in (("verify-link", verify_link), ("status", status), ("cancel", cancel)):
        sub = commands.add_parser(name)
        sub.add_argument("--email", required=True)
        sub.set_defaults(run=function)
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
