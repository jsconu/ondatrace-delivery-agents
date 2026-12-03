"""Browser tracer for approved-decision follow-through across a confirmed dependency.

Synthetic scenario:
- Jira says the upstream API task is due Oct 1.
- A human approves moving it to Oct 20.
- Customer Launch depends on that exact task.
- Salesforce carries an explicit Oct 15 customer commitment.

Ondatrace must not propagate the decision through the inferred relationship. After a separate human
confirmation of the relationship, it may surface the concrete commitment miss for review, while
leaving the downstream plan and source systems untouched.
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
from pmo_agents.schedule.sources import record_task_source
from pmo_agents.state_change_proposals import create_state_change_proposal
from webapp.auth import hash_password
from webapp.terms import TERMS_VERSION

OUT = Path("artifacts/decision-diffusion")
BASE = "http://127.0.0.1:8767"


def seed(conn, password):
    suffix = uuid4().hex[:10]
    org = str(conn.execute(
        "INSERT INTO orgs (name, is_pilot, automation_enabled) VALUES (%s, true, false) RETURNING id",
        ("Decision follow-through sample",),
    ).fetchone()["id"])
    email = f"reviewer-{suffix}@example.test"
    user_id = str(conn.execute(
        "INSERT INTO users (email, password_hash) VALUES (%s, %s) RETURNING id",
        (email, hash_password(password)),
    ).fetchone()["id"])
    conn.execute(
        "INSERT INTO user_orgs (org_id, user_id, is_owner) VALUES (%s, %s, true)",
        (org, user_id),
    )
    conn.execute(
        "INSERT INTO user_consents (user_id, terms_version) VALUES (%s, %s)",
        (user_id, TERMS_VERSION),
    )

    projects = []
    tasks = []
    for project_name, task_title in (
        ("Identity API", "Publish authentication endpoint"),
        ("Customer Launch", "Enable customer sign-in"),
    ):
        project_id = str(conn.execute(
            "INSERT INTO projects (org_id, project_name, status) VALUES (%s, %s, 'finalized') RETURNING id",
            (org, project_name),
        ).fetchone()["id"])
        task_id = str(conn.execute(
            "INSERT INTO tasks (project_id, title, status) VALUES (%s, %s, 'in_progress') RETURNING id",
            (project_id, task_title),
        ).fetchone()["id"])
        projects.append(project_id)
        tasks.append(task_id)

    conn.execute(
        "INSERT INTO task_dependencies (task_id, depends_on_task_id) VALUES (%s, %s)",
        (tasks[1], tasks[0]),
    )
    conn.execute("UPDATE tasks SET due_date = '2026-10-01' WHERE id = %s", (tasks[0],))
    record_task_source(
        conn,
        tasks[0],
        "jira",
        "API-1 · Publish authentication endpoint",
        external_source="jira",
        external_id="API-1",
        fields=["due_date"],
        observed_values={"due_date": "2026-10-01"},
        url="https://example.atlassian.net/browse/API-1",
    )

    decision_message = str(conn.execute(
        """INSERT INTO inbox_messages (org_id, source, author, body)
           VALUES (%s, 'manual', 'Program sponsor',
                   'Approved: move the authentication endpoint delivery date to October 20, 2026.')
           RETURNING id""",
        (org,),
    ).fetchone()["id"])
    proposal_id = create_state_change_proposal(
        conn,
        org_id=org,
        project_id=projects[0],
        target_type="task",
        target_id=tasks[0],
        field_name="due_date",
        current_value="2026-10-01",
        proposed_value="2026-10-20",
        rationale="Program sponsor approved the delivery-date move.",
        evidence_refs=[{"source": "manual", "message_id": decision_message}],
    )

    commitment_message = str(conn.execute(
        """INSERT INTO inbox_messages (org_id, source, author, body, source_url)
           VALUES (%s, 'salesforce_signal', 'Account executive',
                   'Customer Launch commitment: October 15, 2026.',
                   'https://example.my.salesforce.com/lightning/r/Opportunity/006000000000002AAA/view')
           RETURNING id""",
        (org,),
    ).fetchone()["id"])
    commitment_claim = record_claim(
        conn,
        org_id=org,
        project_id=projects[1],
        subject_type="project",
        subject_id=projects[1],
        predicate="committed_delivery_date",
        value="2026-10-15",
        evidence_refs=[{"source": "salesforce_signal", "message_id": commitment_message}],
    )
    assert proposal_id and commitment_claim

    return {
        "org": org,
        "user": (user_id, email),
        "projects": projects,
        "tasks": tasks,
        "proposal_id": proposal_id,
        "decision_message": decision_message,
        "commitment_message": commitment_message,
    }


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
    # Its own client address, so the login rate limit doesn't count the earlier walkthroughs' logins.
    context = browser.new_context(
        viewport={"width": 1365, "height": 1000},
        extra_http_headers={"X-Forwarded-For": "203.0.113.10"},
    )
    context.tracing.start(screenshots=True, snapshots=True)
    page = context.new_page()
    try:
        login(page, data["user"][1], password, org)

        proposal_detail = f"/orgs/{org}/today/items/proposal/{data['proposal_id']}"
        link = page.locator(f'a.card-title-link[href="{proposal_detail}"]').first
        expect(link).to_be_visible()
        expect(link).to_contain_text("Publish authentication endpoint")
        capture(page, "01-approved-change-awaiting-review")
        link.click()

        expect(page.get_by_text("2026-10-01", exact=True)).to_be_visible()
        expect(page.get_by_text("2026-10-20", exact=True)).to_be_visible()
        page.get_by_role("button", name="Accept", exact=True).click()
        page.wait_for_load_state("networkidle")

        assert str(conn.execute(
            "SELECT due_date FROM tasks WHERE id = %s", (data["tasks"][0],)
        ).fetchone()["due_date"]) == "2026-10-20"
        decision = conn.execute(
            "SELECT * FROM decision_records WHERE org_id = %s AND decision_key = %s",
            (org, f"applied:{data['proposal_id']}"),
        ).fetchone()
        assert decision and decision["applied_change"]["value"] == "2026-10-20"

        # The source artifact can already be divergent, but the downstream project is not a place
        # to review until the inferred dependency gets an independent human confirmation.
        assert not conn.execute(
            """SELECT 1 FROM decision_impacts
               WHERE org_id = %s AND target_project_id = %s
                 AND artifact_key LIKE 'relationship:%%'""",
            (org, data["projects"][1]),
        ).fetchone()
        expect(page.get_by_role("link", name="Customer promise at risk: Customer Launch", exact=True)).to_have_count(0)
        capture(page, "02-decision-recorded-no-unverified-propagation")

        page.get_by_role("button", name="Check for updates", exact=True).click()
        page.wait_for_load_state("networkidle")
        connection_proposal = conn.execute(
            "SELECT id FROM state_change_proposals WHERE org_id = %s "
            "AND target_type = 'execution_relationship' AND status = 'open'",
            (org,),
        ).fetchone()
        assert connection_proposal
        connection_detail = f"/orgs/{org}/today/items/proposal/{connection_proposal['id']}"
        page.locator(f'a.card-title-link[href="{connection_detail}"]').first.click()
        expect(page.get_by_role("button", name="Confirm relationship", exact=True)).to_be_visible()
        page.get_by_role("button", name="Confirm relationship", exact=True).click()
        page.wait_for_load_state("networkidle")

        relationship = conn.execute(
            "SELECT * FROM project_relationships WHERE org_id = %s AND relationship_type = 'dependency'",
            (org,),
        ).fetchone()
        assert relationship

        downstream = conn.execute(
            """SELECT di.*, pf.id AS finding_id
               FROM decision_impacts di
               JOIN portfolio_findings pf ON pf.org_id = di.org_id
                 AND pf.evidence_refs @> jsonb_build_array(jsonb_build_object('decision_impact_id', di.id::text))
               WHERE di.org_id = %s AND di.target_project_id = %s
                 AND di.artifact_key LIKE 'relationship:%%'""",
            (org, data["projects"][1]),
        ).fetchone()
        assert downstream and downstream["observation"] == "divergent"
        assert str(downstream["expected_value"]) == "2026-10-20"
        assert str(downstream["observed_value"]) == "2026-10-15"

        link = page.get_by_role("link", name="Customer promise at risk: Customer Launch", exact=True).first
        expect(link).to_be_visible()
        capture(page, "03-confirmed-relationship-surfaces-commitment-risk")
        link.click()

        actions = page.locator('.item-actions')
        observation = actions.locator('p').filter(has_text='Latest observation:')
        expect(observation).to_be_visible()
        expect(observation).to_contain_text('divergent')
        connection = actions.locator('p').filter(has_text='Connected projects:')
        expect(connection).to_be_visible()
        expect(connection).to_contain_text('Identity API → Customer Launch')
        expect(actions.get_by_text("Approved value: 2026-10-20", exact=False)).to_be_visible()
        expect(actions.get_by_text("Observed source value: 2026-10-15", exact=False)).to_be_visible()
        expect(page.locator('.item-lede')).to_contain_text("after Customer Launch's customer commitment")
        expect(actions.get_by_text("Confirmed connections do not establish that another team's plan changed", exact=False)).to_be_visible()
        capture(page, "04-specific-downstream-follow-through")

        # Surfacing the gap must not silently rewrite the downstream task or Salesforce evidence.
        downstream_task = conn.execute(
            "SELECT due_date, status FROM tasks WHERE id = %s", (data["tasks"][1],)
        ).fetchone()
        assert downstream_task["due_date"] is None and downstream_task["status"] == "in_progress"
        assert conn.execute(
            "SELECT body FROM inbox_messages WHERE id = %s", (data["commitment_message"],)
        ).fetchone()["body"] == "Customer Launch commitment: October 15, 2026."
    except Exception:
        capture(page, "FAILED")
        raise
    finally:
        context.tracing.stop(path=str(OUT / "trace.zip"))
        context.close()


def main():
    dsn = os.environ["DATABASE_URL"]
    options = conninfo_to_dict(dsn)
    if not options.get("dbname", "").endswith("_test") or options.get("host") not in ("localhost", "127.0.0.1"):
        raise SystemExit("Decision diffusion walkthrough requires a local *_test database.")

    OUT.mkdir(parents=True, exist_ok=True)
    password = secrets.token_urlsafe(24)
    result = {"scenario": "approved-upstream-date-vs-customer-commitment", "passed": False}
    with (OUT / "server.log").open("w") as log:
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "webapp.main:app", "--host", "127.0.0.1", "--port", "8767"],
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
                data = seed(conn, password)
                browser = pw.chromium.launch()
                try:
                    run_flow(browser, conn, data, password)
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
