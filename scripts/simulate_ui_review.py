"""Two UI/visual-design feedback simulations, submitted through the real POST /feedback route,
grounded in an actual visual inspection of the running app (Demo Org, see scripts/seed_demo.py) --
not invented opinions. Every finding below was confirmed by really navigating the Browser pane,
taking real screenshots, and in several cases inspecting computed CSS / real DOM structure before
being written up -- see the accompanying chat message for the full annotated findings.

Two panels:
  1. UI_PRESSURE_TEST_PANEL -- 8 reviewers, each with a distinct visual lens (accessibility,
     mobile, dark-mode, information density, first impressions, scheduling/Gantt, microcopy,
     brand identity), submitting a handful of specific observations each.
  2. SENIOR_DESIGNER -- one very thorough, critical reviewer covering the same visual audit in
     full, organized by severity.

Both operate against the existing "Demo Org" (scripts/seed_demo.py) rather than a fresh empty
org, since visual/layout critique needs real, populated pages to look at.

Usage:
    python scripts/seed_demo.py   # (re)populate Demo Org first, if not already done
    python -m scripts.simulate_ui_review
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from pmo_agents.observability import init_sentry
from webapp import queries
from webapp.auth import hash_password
from webapp.main import app
from webapp.terms import TERMS_VERSION

EMAIL_DOMAIN = "ui-review-sim.test"
PASSWORD = "ui-review-2026"
DEMO_ORG_NAME = "Demo Org"


def _org_and_projects(conn) -> tuple[str, dict[str, str]]:
    org = conn.execute("SELECT id FROM orgs WHERE name = %s", (DEMO_ORG_NAME,)).fetchone()
    if org is None:
        raise SystemExit("Demo Org not found -- run `python scripts/seed_demo.py` first.")
    org_id = str(org["id"])
    rows = conn.execute(
        "SELECT id, project_name FROM projects WHERE org_id = %s", (org_id,)
    ).fetchall()
    return org_id, {r["project_name"]: str(r["id"]) for r in rows}


REVIEWERS = [
    {
        "name": "Priya Chandrasekaran",
        "role": "Accessibility specialist",
        "findings": [
            ("{portfolio}",
             "Confirmed via computed styles: the health-status badges (on_track/at_risk/off_track/"
             "etc.) DO have a rounded pill background, but the padding is only ~1.6px vertical -- "
             "so the pill is barely wider than the text itself. Combined with very pale background "
             "colors (e.g. rgb(209,250,229) for on_track against a white page), these read almost "
             "as plain colored text rather than a clearly-bounded status chip. Worth checking "
             "against WCAG non-text contrast guidance, not just text-color contrast."),
            ("{schedule}",
             "The Gantt chart's row labels are 9px SVG text (confirmed in the markup) -- this "
             "doesn't scale with the 'Switch to larger text' toggle at all, since SVG font-size is "
             "hardcoded, not driven by the page's rem-based CSS. Someone who turns on larger text "
             "specifically because they're struggling to read small text will still hit a wall on "
             "this one chart."),
            ("/help",
             "The mic emoji next to 'Talk instead' is the only emoji used as a UI element anywhere "
             "I've seen in this app -- everything else is plain text, no icons at all. Screen "
             "reader behavior for an emoji-as-icon can be inconsistent across readers; a real "
             "aria-label or plain text link would be more predictable."),
        ],
    },
    {
        "name": "Marcus Reid",
        "role": "Mobile-first reviewer",
        "findings": [
            ("{backlog}",
             "On a real 375px mobile viewport, the Backlog table overflows horizontally -- "
             "'CONFIRMED_IN_SCOPE' and 'NEEDS_STAKEHOLDER_DECISION' get cut off mid-word with a "
             "scrollbar at the bottom, and the Effort/Rank/Score/Deliverable-acceptance columns are "
             "pushed off-screen entirely. On a phone, this table is close to unusable without "
             "scrolling sideways repeatedly."),
            ("{schedule}",
             "The Gantt chart itself is a fixed-viewBox SVG that scales down proportionally on "
             "mobile, which means the already-tiny 9px row labels become genuinely illegible at "
             "phone width -- this is the single worst mobile experience in the app."),
            ("/orgs",
             "The top nav (Getting started / Portfolio / Projects / Comms Drafts / Activity / "
             "Suggestions / Notifications) just wraps onto 2-3 uneven lines on mobile with no "
             "hamburger menu or scroll-can't-see-all-tabs affordance -- functional, but doesn't "
             "feel designed for a phone."),
        ],
    },
    {
        "name": "Yuki Tanaka",
        "role": "Dark-mode daily user",
        "findings": [
            ("{project_detail}",
             "Dark mode is genuinely well done overall -- background, text, and even the pale "
             "badges actually read BETTER against the dark navy than they do on white (the low "
             "saturation issue is really a light-mode problem more than a dark-mode one). One real "
             "miss: the 'This organization hasn't set up billing yet' banner keeps its light-mode "
             "cream/yellow background in dark mode, which reads as a glaring, jarring patch against "
             "an otherwise cohesive dark palette -- looks like it was missed when dark mode was "
             "themed."),
        ],
    },
    {
        "name": "Devon Okafor",
        "role": "Information-density / power-user PM",
        "findings": [
            ("{project_detail}",
             "This page is a single, very long vertical scroll of same-weight H2 sections "
             "(Operating mode, Narrative, Citations, Blockers, Milestones, Accomplishments, Open "
             "risks, Open issues, six 'View X ->' links, Closure) with no in-page navigation, no "
             "tabs, no visual grouping into 'at a glance' vs 'detail.' Every section looks equally "
             "important because every section IS styled identically -- a thin rule and an H2, "
             "repeated ten-plus times."),
            ("{backlog}",
             "Same pattern here (Backlog items, Add backlog item, Health, Orphaned items, Open "
             "scope decisions) -- this is clearly systemic across every detail page in the app, not "
             "a one-off. I'd want either a tabbed layout or a persistent side nav so I'm not "
             "scrolling past four unrelated forms to get back to the top of a long project page."),
            ("{project_detail}",
             "The OFF_TRACK status badge appears right under the Operating Mode section with no "
             "'Status' heading of its own -- every other fact on this page sits under a clear H2, "
             "but the single most important number on the whole page (is this project healthy?) "
             "doesn't get one."),
        ],
    },
    {
        "name": "Sofia Bianchi",
        "role": "First-time visitor / trust & first impressions",
        "findings": [
            ("{project_detail}",
             "'Run scan' (triggers a real Status+Risk re-evaluation) and 'Update' (a small "
             "dropdown save) are visually IDENTICAL plain white bordered buttons, side by side in "
             "different sections -- nothing signals that one is a meaningfully bigger action than "
             "the other. Meanwhile on the Schedule page, 'Add task'/'Add milestone' ARE filled blue "
             "primary buttons. The primary-vs-secondary button treatment exists in this design "
             "system, it's just inconsistently applied page to page."),
            ("{schedule}",
             "The Milestones table shows 'planned (was None)' and 'completed (was None)' in the "
             "Status column -- 'was None' reads like a leaked debug value, not real copy. As a "
             "first-time user this is the kind of small thing that makes a product feel unfinished "
             "even when the underlying feature clearly works."),
            ("/orgs",
             "The brand mark in the top-left is just the plain lowercase text 'pmo-agents' -- no "
             "logo, no color treatment, nothing distinguishing it as a wordmark rather than "
             "incidental page text. Combined with the generic name itself, the very first thing a "
             "new visitor sees doesn't signal 'considered product.'"),
        ],
    },
    {
        "name": "Carlos Iglesias",
        "role": "Construction/scheduling power user",
        "findings": [
            ("{schedule}",
             "Real numbers from the rendered SVG: task bars are 15 units wide by 24 tall in a "
             "1000-wide viewBox -- essentially small squares regardless of how long the task "
             "actually runs, not proportionally-scaled duration bars. A Gantt chart's whole value "
             "is 'bar length = duration at a glance' -- right now every short-to-medium task looks "
             "like the same little tick mark, so I can't eyeball which tasks are long vs. short "
             "without opening each one."),
            ("{schedule}",
             "There's no date axis or gridline inside the chart itself -- the date range "
             "(2026-07-07 to 2026-09-10) is printed as a caption ABOVE the chart, but nothing "
             "inside marks where 'today' or any specific week falls. I have to do the math myself "
             "to figure out where we are in the timeline."),
            ("{schedule}",
             "Row labels sit at the far left with no gridlines or alternating row banding to help "
             "my eye track a label across to its bar in a chart with several rows -- easy to "
             "mis-read which label goes with which bar once there are more than 3-4 rows."),
        ],
    },
    {
        "name": "Hana Kim",
        "role": "Copy / microcopy reviewer",
        "findings": [
            ("{backlog}",
             "Genuinely good line I want to call out as a positive, not just a complaint: 'This "
             "won't have a priority score or rank until Backlog/BA's own grooming pass reviews it "
             "-- that's expected, not a bug.' That's exactly the right tone -- reassuring, specific, "
             "doesn't leave me wondering if something's broken."),
            ("{schedule}",
             "By contrast, 'planned (was None)' / 'completed (was None)' on the same general area "
             "of the product reads like an internal state-diff nobody wrote real copy for. Same "
             "product, two very different levels of care in the same session."),
            ("{backlog}",
             "Enum values rendered as uppercase badge text ('NEEDS_STAKEHOLDER_DECISION', "
             "'CONFIRMED_IN_SCOPE') keep the underscore from the database value instead of being "
             "converted to real words with spaces -- reads like raw data, not authored copy."),
        ],
    },
    {
        "name": "Astrid Lindberg",
        "role": "Brand / visual identity reviewer",
        "findings": [
            ("/orgs",
             "There's no visual identity here at all beyond the one blue accent color -- no logo "
             "mark, no distinctive typography choice (looks like the system default sans-serif "
             "throughout), no illustration or personality anywhere. Functionally clean, but nothing "
             "about the look would tell me which product I'm using if you covered the wordmark."),
            ("{portfolio}",
             "The whole palette is: one blue, plus pale green/amber/red/gray/purple for badges. "
             "That's a reasonable start for a status-badge system, but there's no secondary or "
             "accent color doing any other work anywhere -- headings, buttons, links, and badges "
             "are the entire visual vocabulary of the product."),
        ],
    },
]

SENIOR_DESIGNER_FINDINGS = [
    ("severity: high", "{schedule}",
     "The Gantt chart is the single most visually distinctive component in the product, and it's "
     "currently the weakest one. Concretely, from the rendered SVG: task bars render at a fixed "
     "15x24 unit size regardless of actual duration (confirmed against the real markup), there is "
     "no date axis/gridline inside the chart area itself, and row labels are 9px text with no "
     "row banding to anchor them to their bar. A Gantt chart that can't communicate relative "
     "duration at a glance isn't really doing a Gantt chart's job yet -- this deserves a real "
     "pass, not a tweak."),
    ("severity: high", "{backlog}",
     "On a real mobile viewport (375px) the Backlog table overflows horizontally with enum badge "
     "text cut off mid-word and several columns pushed entirely off-screen. This isn't a "
     "graceful-degradation issue, it's non-functional on a phone."),
    ("severity: medium", "all detail pages",
     "Systemic pattern across Project Detail, Backlog, and Schedule: every page is one long "
     "vertical scroll of identically-weighted H2-divided sections with a thin rule between each "
     "one. Nothing signals which section matters most, there's no in-page navigation, and "
     "unrelated concerns (viewing data vs. filling out a form) sit in the same visual register. "
     "This is the highest-leverage fix available -- it affects every complex page in the app at "
     "once, not just one."),
    ("severity: medium", "{project_detail}",
     "Button hierarchy is inconsistent page to page: Schedule's 'Add task'/'Add milestone' are "
     "filled blue primary buttons, while Project Detail's 'Run scan' (a meaningfully bigger, "
     "real-cost action) and 'Update' are both plain white bordered buttons with no visual "
     "distinction between them. The design system clearly HAS a primary-button style -- it's "
     "just not applied by any consistent rule."),
    ("severity: medium", "{portfolio}",
     "Status badges technically have a pill background (confirmed: border-radius 999px, real "
     "background colors), but ~1.6px of vertical padding and very pale background colors mean "
     "they read closer to plain colored text than a clearly-bounded chip, especially in light "
     "mode against a white page. Ironically these read noticeably better in dark mode, where the "
     "same pale colors have more to contrast against."),
    ("severity: low", "{schedule}",
     "'planned (was None)' / 'completed (was None)' status text on the Milestones table reads "
     "like an unfinished debug string, not real copy -- a small thing, but exactly the kind of "
     "detail a picky reviewer notices immediately and a user remembers."),
    ("severity: low", "dark mode",
     "The billing-setup warning banner keeps its light-mode cream/yellow background in dark mode "
     "-- everything else on the page clearly got real dark-mode treatment, this one alert box was "
     "missed."),
    ("severity: low", "/help",
     "One lone mic emoji ('Talk instead') is the only emoji-as-icon anywhere in an otherwise "
     "entirely text-based, icon-free visual language -- inconsistent with the rest of the "
     "product's restraint."),
    ("severity: low", "/orgs",
     "No visual identity beyond one accent blue and the system default sans-serif -- a plain "
     "lowercase wordmark with no mark, no distinctive type choice, no secondary color doing any "
     "work beyond status badges. Clean, but forgettable; worth revisiting once the product has a "
     "real name (see the naming discussion)."),
]


def _login(client: TestClient, email: str) -> None:
    resp = client.post("/login", data={"email": email, "password": PASSWORD}, follow_redirects=False)
    assert resp.status_code == 303, f"login failed for {email}: {resp.text[:200]}"
    client.cookies.update(resp.cookies)


def _feedback(client: TestClient, page_path: str, message: str) -> None:
    resp = client.post("/feedback", data={"page_path": page_path, "message": message}, follow_redirects=False)
    assert resp.status_code == 303, resp.text[:300]


def _slug(name: str, idx: int) -> str:
    base = "".join(ch.lower() if ch.isalnum() else "." for ch in name).strip(".")
    while ".." in base:
        base = base.replace("..", ".")
    return f"{base}{idx}@{EMAIL_DOMAIN}"


def _cleanup(conn) -> None:
    conn.execute("DELETE FROM users WHERE email LIKE %s", (f"%@{EMAIL_DOMAIN}",))


def main() -> None:
    from pmo_agents.db import get_conn

    client = TestClient(app)

    with get_conn() as conn:
        _cleanup(conn)
        org_id, projects = _org_and_projects(conn)
        conn.commit()

    paths = {
        "portfolio": f"/orgs/{org_id}/portfolio",
        "project_detail": f"/orgs/{org_id}/projects/{projects['Website Redesign']}",
        "backlog": f"/orgs/{org_id}/projects/{projects['Website Redesign']}/backlog",
        "schedule": f"/orgs/{org_id}/projects/{projects['Website Redesign']}/schedule",
    }

    idx = 0
    total = 0
    for reviewer in REVIEWERS:
        idx += 1
        email = _slug(reviewer["name"], idx)
        with get_conn() as conn:
            queries.create_user(conn, email, hash_password(PASSWORD), [org_id])
            user = queries.get_user_by_email(conn, email)
            conn.execute(
                "INSERT INTO user_consents (user_id, terms_version) VALUES (%s, %s)",
                (user["id"], TERMS_VERSION),
            )
            conn.commit()
        _login(client, email)
        for path_key, message in reviewer["findings"]:
            path = path_key.format(**paths) if "{" in path_key else path_key
            _feedback(client, path, f"[{reviewer['role']}] {message}")
            total += 1
        print(f"{reviewer['name']} ({reviewer['role']}): {len(reviewer['findings'])} findings submitted")

    idx += 1
    email = _slug("senior UI designer review", idx)
    with get_conn() as conn:
        queries.create_user(conn, email, hash_password(PASSWORD), [org_id])
        user = queries.get_user_by_email(conn, email)
        conn.execute(
            "INSERT INTO user_consents (user_id, terms_version) VALUES (%s, %s)",
            (user["id"], TERMS_VERSION),
        )
        conn.commit()
    _login(client, email)
    for severity, path_key, message in SENIOR_DESIGNER_FINDINGS:
        path = path_key.format(**paths) if "{" in path_key else path_key
        _feedback(client, path, f"[Senior UI Designer, {severity}] {message}")
        total += 1
    print(f"Senior UI Designer: {len(SENIOR_DESIGNER_FINDINGS)} findings submitted")

    print(f"\nTotal UI/visual feedback rows submitted: {total}")


if __name__ == "__main__":
    init_sentry("script:simulate_ui_review")
    main()
