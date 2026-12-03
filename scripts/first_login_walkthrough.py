"""Browser walkthrough of a new pilot's first minutes, as each person would actually arrive.

1. The operator provisions a pilot (the real `webapp.cli provision-pilot`), which creates the Owner.
2. The Owner logs in for the first time: terms, the role question, the three sources, meeting tools,
   the outcome, then Today, Sources, Meetings, Settings and the Members page, where they invite a PM.
3. The PM accepts the invitation, logs in for the first time: terms, the role question, then Today
   and Meetings.

Every page is saved as a screenshot and its text, at desktop and phone width, for a person to review.
This records the experience; its only hard checks are that each step can be completed.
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

from psycopg.conninfo import conninfo_to_dict
from playwright.sync_api import sync_playwright

OUT = Path("artifacts/first-login")
PORT = 8767
BASE = f"http://127.0.0.1:{PORT}"
DESKTOP = {"width": 1280, "height": 900}
PHONE = {"width": 390, "height": 844}
STEPS: list[dict] = []


def capture(page, name, note=""):
    page.wait_for_load_state("networkidle")
    page.screenshot(path=str(OUT / f"{name}.png"), full_page=True)
    (OUT / f"{name}.txt").write_text(page.locator("body").inner_text(), encoding="utf-8")
    STEPS.append({"name": name, "url": page.url.replace(BASE, ""), "note": note})


def provision(password: str) -> dict:
    email = f"owner-{uuid4().hex[:8]}@example.test"
    out = subprocess.run([sys.executable, "-m", "webapp.cli", "provision-pilot", "--name", "Northwind Pilot",
                          "--email", email, f"--password={password}"], capture_output=True, text=True, check=True)
    result = json.loads(out.stdout)
    return {"org": result["org_id"], "email": email}


def log_in(page, email, password):
    page.goto(BASE + "/login")
    page.get_by_label("Email", exact=True).fill(email)
    page.get_by_label("Password", exact=True).fill(password)
    page.get_by_role("button", name="Log in", exact=True).click()
    page.wait_for_load_state("networkidle")


def accept_terms(page, prefix):
    if "/terms" not in page.url:
        return
    capture(page, f"{prefix}-terms", "First page after the first login.")
    for box in page.locator('form[action="/terms/accept"] input[type=checkbox]').all():
        box.check()
    page.get_by_role("button", name="Agree and continue").click()
    page.wait_for_load_state("networkidle")


def choose_role(page, prefix, role):
    if "/pilot-setup" not in page.url:
        raise AssertionError(f"expected the role question, got {page.url}")
    capture(page, f"{prefix}-setup-role")
    page.locator(f'input[name=work_role][value="{role}"]').check()
    page.get_by_role("button", name="Continue").click()
    page.wait_for_load_state("networkidle")


def owner_flow(browser, org, email, password):
    ctx = browser.new_context(viewport=DESKTOP)
    page = ctx.new_page()
    page.goto(BASE + "/")
    capture(page, "01-home-signed-out", "What a new visitor sees.")
    page.goto(BASE + "/login")
    capture(page, "02-login")
    log_in(page, email, password)
    accept_terms(page, "03-owner")
    choose_role(page, "04-owner", "leader")

    capture(page, "05-owner-setup-sources")
    page.get_by_role("button", name="Save and continue").click()  # nothing chosen: see the error
    capture(page, "06-owner-setup-sources-empty-error", "Submitted with nothing chosen.")
    for key in ("jira", "slack", "microsoft_365"):
        page.locator(f'input[name=sources][value="{key}"]').check()
    page.get_by_role("button", name="Save and continue").click()
    page.wait_for_load_state("networkidle")

    capture(page, "07-owner-setup-meetings")
    for key in ("zoom", "teams"):
        page.locator(f'input[name=tools][value="{key}"]').check()
    page.locator('input[name=participants_told]').check()
    page.get_by_role("button", name="Turn on meeting transcripts").click()
    page.wait_for_load_state("networkidle")

    capture(page, "08-owner-setup-outcome")
    page.locator('textarea[name=outcome]').fill("Move all customers to the new billing system by March 31")
    page.locator('textarea[name=commitments]').fill("Billing migration done by Jan 15\nSecurity review signed off before launch")
    page.get_by_role("button", name="Save and continue").click()
    page.wait_for_load_state("networkidle")

    capture(page, "09-owner-landing", "Where the Owner lands after setup.")
    for path, name in ((f"/orgs/{org}/sources", "10-owner-sources"), (f"/orgs/{org}/meetings", "11-owner-meetings"),
                       (f"/orgs/{org}/settings", "12-owner-settings"), (f"/orgs/{org}/members", "13-owner-members")):
        page.goto(BASE + path)
        capture(page, name)

    pm_email = f"pm-{uuid4().hex[:8]}@example.test"
    page.locator('form[action$="/members/invite"] input[name=email]').fill(pm_email)
    page.get_by_role("button", name="Send invite").click()
    capture(page, "14-owner-invite-result", "After inviting a project manager.")
    link = page.get_by_label("Invitation link").input_value()

    phone = browser.new_context(viewport=PHONE, is_mobile=True, has_touch=True, storage_state=ctx.storage_state())
    ppage = phone.new_page()
    for path, name in ((f"/orgs/{org}/today", "15-owner-phone-today"), (f"/orgs/{org}/meetings", "16-owner-phone-meetings")):
        ppage.goto(BASE + path)
        capture(ppage, name)
    phone.close()
    ctx.close()
    return link


def pm_flow(browser, org, link, password):
    """The PM opens the link the Owner sent them (shown to the Owner while email isn't set up)."""
    ctx = browser.new_context(viewport=PHONE, is_mobile=True, has_touch=True)
    page = ctx.new_page()
    page.goto(link.replace(link.split("/join")[0], BASE))
    capture(page, "20-pm-phone-join", "The invitation link, opened on a phone.")
    page.get_by_label("Password", exact=True).fill(password)
    page.get_by_label("Confirm password", exact=True).fill(password)
    page.get_by_role("button", name="Create account").click()
    page.wait_for_load_state("networkidle")
    accept_terms(page, "22-pm-phone")
    choose_role(page, "23-pm-phone", "project_manager")
    capture(page, "24-pm-phone-landing", "Where the PM lands after the role question.")
    for path, name in ((f"/orgs/{org}/meetings", "25-pm-phone-meetings"), (f"/orgs/{org}/sources", "26-pm-phone-sources")):
        page.goto(BASE + path)
        capture(page, name)
    page.set_viewport_size(DESKTOP)
    page.goto(f"{BASE}/orgs/{org}/today")
    capture(page, "27-pm-desktop-today")
    ctx.close()


def main():
    dsn = os.environ["DATABASE_URL"]
    options = conninfo_to_dict(dsn)
    if not options.get("dbname", "").endswith("_test") or options.get("host") not in ("localhost", "127.0.0.1"):
        raise SystemExit("First-login walkthrough requires a local *_test database.")
    OUT.mkdir(parents=True, exist_ok=True)
    password = secrets.token_urlsafe(18)
    result = {"passed": False, "steps": STEPS}
    env = {**os.environ, "PILOT_SETUP": "true"}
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
            pilot = provision(password)
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                try:
                    link = owner_flow(browser, pilot["org"], pilot["email"], password)
                    pm_flow(browser, pilot["org"], link, password)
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
