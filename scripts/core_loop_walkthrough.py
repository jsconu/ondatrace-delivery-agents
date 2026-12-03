"""Browser walkthrough of the pilot's core loop on simulated AI (docs/pilot-spec.md, build step 2).

A project manager's meeting becomes a suggestion; their leader sees the takeaway straight away but never
the quote; the project manager confirms it; it reaches the linked project as a cross-project
consequence, which the other project manager and the leader see; the leader escalates it and the first
project manager hears about it.

Simulated AI (pmo_agents/llm_simulated.py) reads the meeting, so nothing is sent to a model. Every page
is saved as a screenshot and its text for review, and the hard checks are the privacy and flow rules.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from datetime import datetime, timezone
from urllib.request import urlopen
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from playwright.sync_api import sync_playwright

from webapp.auth import hash_password
from webapp.terms import TERMS_VERSION

OUT = Path("artifacts/core-loop")
PORT = 8768
BASE = f"http://127.0.0.1:{PORT}"
DESKTOP = {"width": 1280, "height": 900}
# Said in the meeting. A leader may see what changed, never these words.
QUOTE = "The Atlas API delivery slipped to November 25 because the vendor is late"
STEPS: list[dict] = []


def capture(page, name, note=""):
    page.wait_for_load_state("networkidle")
    page.screenshot(path=str(OUT / f"{name}.png"), full_page=True)
    (OUT / f"{name}.txt").write_text(page.locator("body").inner_text(), encoding="utf-8")
    STEPS.append({"name": name, "url": page.url.replace(BASE, ""), "note": note})


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def seed(conn, password):
    from pmo_agents.entitlements import grant_entitlement
    from pmo_agents.meeting_agent.tools import set_meeting_analysis_enabled, stage_meeting
    suffix = uuid4().hex[:8]
    org = str(conn.execute(
        "INSERT INTO orgs (name, is_pilot, pilot_sources, pilot_meeting_tools, pilot_outcome) "
        "VALUES ('Northwind Pilot', true, %s, %s, %s) RETURNING id",
        (["jira", "slack", "microsoft_365"], ["zoom"], json.dumps({"outcome": "Launch the new billing platform by March"})),
    ).fetchone()["id"])
    for agent in ("project_signals", "risk", "status", "task_updates", "comms", "portfolio", "digest"):
        grant_entitlement(conn, org, agent)
    people = {}
    for key, role, owner in (("leader", "leader", True), ("pm1", "project_manager", False),
                             ("pm2", "project_manager", False), ("dev", "project_manager", False)):
        email = f"{key}-{suffix}@northwind.test"
        uid = str(conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, %s) RETURNING id",
                               (email, hash_password(password))).fetchone()["id"])
        conn.execute("INSERT INTO user_orgs (org_id, user_id, is_owner, work_role) VALUES (%s, %s, %s, %s)",
                     (org, uid, owner, role))
        conn.execute("INSERT INTO user_consents (user_id, terms_version) VALUES (%s, %s)", (uid, TERMS_VERSION))
        people[key] = {"id": uid, "email": email}
    projects = {}
    for name in ("Atlas", "Beacon"):
        projects[name] = str(conn.execute(
            "INSERT INTO projects (org_id, project_name, status, finalized_at) VALUES (%s, %s, 'finalized', now()) "
            "RETURNING id", (org, name)).fetchone()["id"])
    for project, who, role in (("Atlas", "pm1", "manager"), ("Atlas", "dev", "member"), ("Beacon", "pm2", "manager")):
        conn.execute("INSERT INTO project_members (project_id, user_id, role) VALUES (%s, %s, %s)",
                     (projects[project], people[who]["id"], role))
    # Beacon's launch waits on the Atlas API: the link a cross-project consequence travels along.
    conn.execute("INSERT INTO project_relationships (org_id, source_project_id, target_project_id, relationship_type, "
                 "description, confidence) VALUES (%s, %s, %s, 'dependency', 'Beacon launch testing waits on the Atlas API.', 1.0)",
                 (org, projects["Atlas"], projects["Beacon"]))
    set_meeting_analysis_enabled(conn, org, True)
    meeting = stage_meeting(
        conn, org, "zoom", "Atlas weekly", f"Dana: {QUOTE}. Sam: Testing can start after that.",
        external_id=f"zoom-{suffix}", occurred_at=datetime.now(timezone.utc),
        attendees=[{"name": "PM", "email": people["pm1"]["email"]}, {"name": "Dev", "email": people["dev"]["email"]}],
        owner_user_id=people["pm1"]["id"])
    conn.execute("UPDATE meeting_records SET project_id = %s WHERE id = %s", (projects["Atlas"], meeting))
    return {"org": org, "people": people, "projects": projects}


def read_meetings(conn, org):
    """What the worker does on its own: read finished meetings, here with simulated AI."""
    from pmo_agents.llm_simulated import SimulatedClient
    from pmo_agents.meeting_agent.agent import process_meetings
    return process_meetings(conn, org, max_meetings=5, llm_client=SimulatedClient())


def log_in(browser, email, password):
    ctx = browser.new_context(viewport=DESKTOP)
    page = ctx.new_page()
    page.goto(BASE + "/login")
    page.get_by_label("Email", exact=True).fill(email)
    page.get_by_label("Password", exact=True).fill(password)
    page.get_by_role("button", name="Log in", exact=True).click()
    page.wait_for_load_state("networkidle")
    return ctx, page


def run(browser, conn, data, password):
    org, people = data["org"], data["people"]
    result = read_meetings(conn, org)
    check(result.get("proposals"), f"the meeting produced no suggestion: {result}")
    proposal = str(conn.execute(
        "SELECT id FROM state_change_proposals WHERE org_id = %s AND status = 'open' ORDER BY created_at LIMIT 1",
        (org,)).fetchone()["id"])
    item = f"/orgs/{org}/today/items/proposal/{proposal}"

    # 1. The project manager sees their suggestion, already shared with leaders as a takeaway.
    pm1, page = log_in(browser, people["pm1"]["email"], password)
    page.goto(f"{BASE}/orgs/{org}/today")
    capture(page, "01-pm1-today", "The suggestion from their meeting, on the PM's Today.")
    page.goto(BASE + item)
    capture(page, "02-pm1-item", "The PM's own view: the quote, and that leaders see the takeaway.")
    check(QUOTE in page.content(), "the PM should see what was said in their own meeting")
    check("Your leaders see this takeaway" in page.content(), "the PM should be told leaders see the takeaway")

    # 2. The leader sees it straight away, without the quote.
    leader, lpage = log_in(browser, people["leader"]["email"], password)
    lpage.goto(f"{BASE}/orgs/{org}/today")
    capture(lpage, "03-leader-today-before", "From your project managers, before the PM confirms.")
    check("From your project managers" in lpage.content(), "the leader should see the PM's takeaway on Today")
    lpage.goto(BASE + item)
    capture(lpage, "04-leader-item", "The leader's view of the takeaway: no quote, no sender.")
    check(QUOTE not in lpage.content(), "the leader must never receive the meeting quote")
    check("Shared by the project manager as a takeaway" in lpage.content(), "the leader should see why there's no quote")

    # 3. The project manager confirms it.
    page.goto(BASE + item)
    page.get_by_role("button", name="Accept").first.click()
    page.wait_for_load_state("networkidle")
    capture(page, "05-pm1-after-confirm", "After the PM confirms.")
    status = conn.execute("SELECT status FROM state_change_proposals WHERE id = %s", (proposal,)).fetchone()["status"]
    check(status == "accepted", f"the PM's confirm should accept the suggestion, got {status}")

    # 4. What the worker's checks do next: the confirmed risk reaches the linked project.
    from pmo_agents.today_scan import run_checks
    run_checks(conn, org)
    finding = conn.execute(
        "SELECT id FROM portfolio_findings WHERE org_id = %s AND finding_type = 'cross_project_impact' AND status = 'open'",
        (org,)).fetchone()
    check(finding is not None, "the confirmed Atlas risk should become a cross-project finding for Beacon")
    cross = f"/orgs/{org}/today/items/finding/{finding['id']}"

    pm2, page2 = log_in(browser, people["pm2"]["email"], password)
    page2.goto(BASE + cross)
    capture(page2, "06-pm2-cross-project", "The other project's manager sees the consequence for Beacon.")
    check("Beacon" in page2.content(), "Beacon's manager should see the consequence")
    check(QUOTE not in page2.content(), "the other PM must never receive the meeting quote")

    lpage.goto(f"{BASE}/orgs/{org}/today")
    capture(lpage, "07-leader-today-after", "The leader's Today after the PM confirmed.")
    lpage.goto(BASE + cross)
    capture(lpage, "08-leader-cross-project", "The leader opens the cross-project consequence.")
    check(QUOTE not in lpage.content(), "the leader must never receive the meeting quote")

    # 5. The leader escalates; the project managers hear about it.
    lpage.get_by_role("button", name="Escalate").click()
    lpage.wait_for_load_state("networkidle")
    capture(lpage, "09-leader-escalated")
    page.goto(f"{BASE}/orgs/{org}/today")
    capture(page, "10-pm1-hears", "The PM's Today shows what the leader did.")
    check("What others did on your items" in page.content(), "the PM should hear the leader escalated")
    for ctx in (pm1, leader, pm2):
        ctx.close()


def main():
    dsn = os.environ["DATABASE_URL"]
    options = conninfo_to_dict(dsn)
    if not options.get("dbname", "").endswith("_test") or options.get("host") not in ("localhost", "127.0.0.1"):
        raise SystemExit("Core loop walkthrough requires a local *_test database.")
    OUT.mkdir(parents=True, exist_ok=True)
    password = secrets.token_urlsafe(18)
    result = {"passed": False, "steps": STEPS}
    env = {**os.environ, "PILOT_SETUP": "true", "AI_MAIN_MODEL": "simulated:rules", "AI_LIGHT_MODEL": "simulated:rules"}
    with (OUT / "server.log").open("w") as log:
        server = subprocess.Popen([sys.executable, "-m", "uvicorn", "webapp.main:app", "--host", "127.0.0.1",
                                   "--port", str(PORT)], stdout=log, stderr=log, env=env)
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
                    run(browser, conn, seed(conn, password), password)
                    result["passed"] = True
                finally:
                    browser.close()
        finally:
            (OUT / "results.json").write_text(json.dumps(result, indent=2))
            server.terminate()
            server.wait(timeout=10)
    print(json.dumps({"passed": result["passed"], "steps": len(STEPS)}))
    if not result["passed"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
