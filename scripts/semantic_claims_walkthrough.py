"""Browser tracer for cross-system semantic conflicts using synthetic isolated evidence.

Scenario: Smartsheet says the plan cannot deliver before Nov 5; Salesforce says the customer
commitment is Oct 20. The real Today UI must surface the contradiction, preserve source privacy,
require a human explanation to resolve it, and never silently rewrite the project plan.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from urllib.request import urlopen
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from playwright.sync_api import expect, sync_playwright

from pmo_agents.portfolio_intelligence.claims import record_claim
from webapp.auth import hash_password
from webapp.terms import TERMS_VERSION

OUT = Path("artifacts/semantic-claims")
BASE = "http://127.0.0.1:8766"


def seed(conn, password, scenario='delivery'):
    suffix = uuid4().hex[:10]
    org = str(conn.execute(
        "INSERT INTO orgs (name, is_pilot, automation_enabled) VALUES (%s, true, false) RETURNING id",
        ("Cross-system launch sample",),
    ).fetchone()["id"])

    users = []
    for name, owner in (("reviewer", True), ("other-member", False)):
        email = f"{name}-{suffix}@example.test"
        uid = str(conn.execute(
            "INSERT INTO users (email, password_hash) VALUES (%s, %s) RETURNING id",
            (email, hash_password(password)),
        ).fetchone()["id"])
        conn.execute(
            "INSERT INTO user_orgs (org_id, user_id, is_owner) VALUES (%s, %s, %s)",
            (org, uid, owner),
        )
        conn.execute(
            "INSERT INTO user_consents (user_id, terms_version) VALUES (%s, %s)",
            (uid, TERMS_VERSION),
        )
        users.append((uid, email))

    project = str(conn.execute(
        "INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'Customer Launch', 'finalized') RETURNING id",
        (org,),
    ).fetchone()["id"])

    sources = [
        (
            "smartsheet_signal",
            "Program owner",
            "Customer Launch Plan: earliest delivery is November 5, 2026.",
            "https://app.smartsheet.com/sheets/sample?rowId=9001",
            "earliest_delivery_date",
            "2026-11-05",
        ),
        (
            "salesforce_signal",
            "Account executive",
            "Opportunity: Acme renewal. Customer commitment is October 20, 2026.",
            "https://example.my.salesforce.com/lightning/r/Opportunity/006000000000001AAA/view",
            "committed_delivery_date",
            "2026-10-20",
        ),
    ]
    if scenario == 'budget':
        sources = [
            ('smartsheet_signal', 'Program owner',
             'Customer Launch estimate: USD 650,000 based on the revised implementation scope.',
             'https://app.smartsheet.com/sheets/sample?rowId=9002', 'budget_estimate', '$650k'),
            ('salesforce_signal', 'Budget owner',
             'Customer Launch approved budget: USD 500,000. Additional funding has not been approved.',
             'https://example.my.salesforce.com/lightning/r/Opportunity/006000000000001AAA/view',
             'approved_budget', 'USD 500,000'),
        ]
        conn.execute('UPDATE projects SET budget_estimate = %s WHERE id = %s', ('USD 500,000', project))
    elif scenario == 'progress':
        sources = [
            ('jira_signal', 'Delivery lead',
             'As of 2026-10-02, Customer Launch progress is 50% complete in Jira.',
             'https://example.atlassian.net/browse/LAUNCH-42',
             'percent_complete', '50%'),
            ('smartsheet_signal', 'Program owner',
             'As of 2026-10-02, Customer Launch progress is 65 percent complete in Smartsheet.',
             'https://app.smartsheet.com/sheets/sample?rowId=9003',
             'percent_complete', '65 percent'),
        ]
    message_ids = []
    for source, author, body, url, predicate, value in sources:
        message_id = str(conn.execute(
            """INSERT INTO inbox_messages
               (org_id, source, author, body, source_url, is_personal, owner_user_id)
               VALUES (%s, %s, %s, %s, %s, true, %s) RETURNING id""",
            (org, source, author, body, url, users[0][0]),
        ).fetchone()["id"])
        message_ids.append(message_id)
        claim = record_claim(
            conn,
            org_id=org,
            project_id=project,
            subject_type="project",
            subject_id=project,
            predicate=predicate,
            value=value,
            evidence_refs=[{"source": source, "message_id": message_id, "url": url}],
            period_start='2026-10-02' if predicate == 'percent_complete' else None,
            period_end='2026-10-02' if predicate == 'percent_complete' else None,
        )
        assert claim

    return {"org": org, "users": users, "project": project, "messages": message_ids,
            "scenario": scenario, "source_bodies": [s[2] for s in sources]}


def login(page, email, password, org):
    page.goto(BASE + "/login")
    page.get_by_label("Email", exact=True).fill(email)
    page.get_by_label("Password", exact=True).fill(password)
    page.get_by_role("button", name="Log in", exact=True).click()
    page.wait_for_load_state("networkidle")
    if "/onboarding/role" in page.url:
        page.get_by_role("button", name="Skip for now", exact=True).click()
    page.wait_for_url(f"**/orgs/{org}/today")


def capture(page, name):
    page.screenshot(path=str(OUT / f"{name}.png"), full_page=True)
    (OUT / f"{name}.txt").write_text(page.locator("body").inner_text(), encoding="utf-8")


def run_flow(browser, conn, data, password):
    org = data["org"]
    scenario = data['scenario']
    configs = {
        'delivery': {
            'prefix': '',
            'headline': 'Delivery misses the commitment: Customer Launch',
            'predicates': ('earliest delivery date', 'committed delivery date'),
            'values': ('Nov 5, 2026', 'Oct 20, 2026'),
            'conflict_type': 'delivery_commitment',
            'policy': 'does not change project commitments',
            'reason': 'Launch owners agreed to renegotiate the customer commitment; keep the plan unchanged until that conversation is complete.',
        },
        'budget': {
            'prefix': 'budget-',
            'headline': 'Budget estimate exceeds approved budget: Customer Launch',
            'predicates': ('budget estimate', 'approved budget'),
            'values': ('USD 650,000', 'USD 500,000'),
            'conflict_type': 'budget_constraint',
            'policy': 'does not change project commitments',
            'reason': 'Budget owner approved a scope reduction that fits the existing budget; the estimate owner will update the source plan.',
        },
        'progress': {
            'prefix': 'progress-',
            'headline': 'Conflicting percent complete for Customer Launch',
            'predicates': ('percent complete', 'percent complete'),
            'values': ('50%', '65%'),
            'conflict_type': 'value',
            'policy': 'Resolving this review does not write either value into the project or source system.',
            'reason': 'Delivery owners reconciled the two progress readings and will update the source systems separately.',
        },
    }
    config = configs[scenario]
    prefix = config['prefix']
    headline_text = config['headline']
    predicates = config['predicates']
    values = config['values']
    original_project = conn.execute(
        'SELECT target_completion_date, budget_estimate FROM projects WHERE id = %s', (data['project'],),
    ).fetchone()
    reviewer = browser.new_context(
        viewport={"width": 1365, "height": 1000},
        extra_http_headers={"X-Forwarded-For": "192.0.2.10"},
    )
    reviewer.tracing.start(screenshots=True, snapshots=True)
    page = reviewer.new_page()
    try:
        login(page, data["users"][0][1], password, org)
        page.get_by_role("button", name="Check for updates", exact=True).click()
        page.wait_for_load_state("networkidle")

        finding = conn.execute(
            """SELECT * FROM portfolio_findings
               WHERE org_id = %s AND finding_type = 'contradiction' AND status = 'open'
               ORDER BY created_at DESC, id DESC LIMIT 1""",
            (org,),
        ).fetchone()
        assert finding
        conflict = conn.execute(
            "SELECT * FROM contradiction_records WHERE org_id = %s AND status = 'open'",
            (org,),
        ).fetchone()
        assert conflict and conflict["conflict_type"] == config['conflict_type']

        detail = f"/orgs/{org}/today/items/finding/{finding['id']}"
        headline = page.get_by_role("link", name=headline_text, exact=True)
        expect(headline).to_be_visible()
        capture(page, prefix + "01-conflict-on-today")
        headline.click()

        claims = page.locator('.choice-grid .choice')
        expect(claims).to_have_count(2)
        for index, (predicate, value) in enumerate(zip(predicates, values)):
            card = claims.nth(index)
            expect(card.get_by_text(predicate, exact=False)).to_be_visible()
            expect(card.get_by_text(value, exact=True)).to_be_visible()
        expect(page.get_by_text("Use this value", exact=False)).to_have_count(0)
        expect(page.get_by_text("No source is chosen automatically", exact=False)).to_be_visible()
        # Some policies sit in the folded "How these were connected" section (the progress case); open
        # it first when it's there, the way a reviewer would, rather than asserting on hidden text.
        reasoning = page.locator("details").filter(has=page.locator("#reasoning-heading"))
        if reasoning.count() and not page.get_by_text(config['policy'], exact=False).first.is_visible():
            reasoning.locator("summary").click()
        expect(page.get_by_text(config['policy'], exact=False).first).to_be_visible()
        page.locator("details").filter(has=page.locator("#evidence-heading")).locator("summary").click()
        for body in data['source_bodies']:
            expect(page.get_by_text(body, exact=True)).to_be_visible()
        expect(page.get_by_role("link", name="Open source", exact=True)).to_have_count(2)
        capture(page, prefix + "02-cross-system-evidence")

        # A click with no explanation must leave the finding open and the review on screen.
        page.locator('summary', has_text='Mark complete').first.click()
        page.get_by_role('button', name='Save as complete', exact=True).click()
        expect(page.get_by_label('What resolved this?', exact=True)).to_have_value('')
        assert page.url.endswith(detail)
        assert conn.execute('SELECT status FROM contradiction_records WHERE id = %s',
                            (conflict['id'],)).fetchone()['status'] == 'open'

        # The same conflict is built on the reviewer's personal connected-source evidence.
        outsider_context = browser.new_context(
            viewport={"width": 1365, "height": 1000},
            extra_http_headers={"X-Forwarded-For": "192.0.2.11"},
        )
        try:
            outsider = outsider_context.new_page()
            login(outsider, data["users"][1][1], password, org)
            expect(outsider.get_by_role("link", name=headline_text, exact=True)).to_have_count(0)
            assert outsider.goto(BASE + detail).status == 404
            capture(outsider, prefix + "03-private-from-other-member")
        finally:
            outsider_context.close()

        # Resolution records a human judgment; it does not choose a source or mutate the project.
        page.goto(BASE + detail)
        reason = config['reason']
        page.locator("summary", has_text="Mark complete").first.click()
        page.get_by_label("What resolved this?", exact=True).fill(reason)
        page.get_by_role("button", name="Save as complete", exact=True).click()
        page.wait_for_load_state("networkidle")
        expect(page.get_by_text("removed because you marked it resolved", exact=False)).to_be_visible()
        assert conn.execute(
            "SELECT target_completion_date, budget_estimate FROM projects WHERE id = %s",
            (data["project"],),
        ).fetchone() == original_project
        for message_id, body in zip(data['messages'], data['source_bodies']):
            assert conn.execute('SELECT body FROM inbox_messages WHERE id = %s',
                                (message_id,)).fetchone()['body'] == body
        assert conn.execute(
            "SELECT status FROM contradiction_records WHERE id = %s",
            (conflict["id"],),
        ).fetchone()["status"] == "resolved"
        decision = conn.execute(
            "SELECT * FROM decision_records WHERE org_id = %s ORDER BY created_at DESC, id DESC LIMIT 1",
            (org,),
        ).fetchone()
        assert decision and decision["decision_text"] == "Source conflict resolved"
        assert decision["rationale"] == reason
        assert len([r for r in decision["evidence_refs"] if r.get("message_id")]) == 2
        capture(page, prefix + "04-human-resolution-no-silent-write")
    except Exception:
        capture(page, prefix + 'FAILED')
        raise
    finally:
        reviewer.tracing.stop(path=str(OUT / (prefix + "trace.zip")))
        reviewer.close()


def main():
    dsn = os.environ["DATABASE_URL"]
    options = conninfo_to_dict(dsn)
    if not options.get("dbname", "").endswith("_test") or options.get("host") not in ("localhost", "127.0.0.1"):
        raise SystemExit("Semantic claims walkthrough requires a local *_test database.")

    OUT.mkdir(parents=True, exist_ok=True)
    password = secrets.token_urlsafe(24)
    result = {"scenario": "smartsheet-vs-salesforce", "passed": False, "scenarios": []}
    with (OUT / "server.log").open("w") as log:
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "webapp.main:app", "--host", "127.0.0.1", "--port", "8766"],
            stdout=log,
            stderr=log,
        )
        try:
            for _ in range(60):
                try:
                    with urlopen(BASE + "/login", timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    if server.poll() is not None:
                        raise RuntimeError("Web app failed to start; inspect server.log")
                    time.sleep(.5)
            else:
                raise RuntimeError("Web app startup timed out")

            with psycopg.connect(dsn, row_factory=dict_row, autocommit=True) as conn, sync_playwright() as pw:
                browser = pw.chromium.launch()
                try:
                    for scenario in ('delivery', 'budget', 'progress'):
                        outcome = {'scenario': scenario, 'passed': False}
                        result['scenarios'].append(outcome)
                        run_flow(browser, conn, seed(conn, password, scenario), password)
                        outcome['passed'] = True
                    result["passed"] = True
                finally:
                    browser.close()
        finally:
            (OUT / "results.json").write_text(json.dumps(result, indent=2))
            server.terminate()
            server.wait(timeout=10)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
