# Ondatrace MCP App

## Card v28: the suggested next step comes first

When the server names a `recommended_action` for a finding (a date it can suggest, or asking someone to confirm
a date), that action's form moves to the top of "What you can do" in a labelled box and the others follow under
"Other things you can do". Without one, the order is unchanged. Claude keeps the card it loaded when the
connector was connected, so after a version bump an existing connection shows the old card until it is
disconnected and connected again. See `tests/schedule-actions.spec.mjs`.

## Card v27: one-step date change

The target date form on a finding carries the finding's headline and reason, the people to check with first
and, when the server has a basis for one, a suggested date. Picking a date runs the linked-project check on its
own, so there is no Preview button; Save is the only action and nothing is saved before it. See
`tests/schedule-actions.spec.mjs` and `tests/test_mcp_schedule_guidance.py`. The real-Claude check is still open.

## Card v26: visible motion

Opening a finding or its evidence rises in over 480 ms (from transparent, 28 px low and slightly small); returning
to the list settles in over 320 ms. The earlier 250 ms fade from 35% opacity was too faint to notice. Reduced
motion still disables both. Mock-host tests pass; the real-Claude check is still open.

## Card v24: Motion V1 (bundle rebuilt 2026-11-11)

The generated `src/pmo_agents/mcp_app.html` was rebuilt from the source below and is served at
`workspace-v24`. The mock-host tests pass; the real-Claude host drill is still open, so the release
caveat below now covers only that drill.

### Original source note

The source app's `showView` now marks entered detail/evidence views for a subtle 250 ms internal fade/lift/scale. CSS disables it for `prefers-reduced-motion: reduce`. This does not dim or manipulate Claude's host UI and adds no tool calls or new permissions. `tests/today-rows.spec.mjs` includes opening, back navigation and reduced-motion coverage.

**Release caveat:** The shipped Python UI is the generated `src/pmo_agents/mcp_app.html`, not these source files. The resource has **not yet been rebuilt from these edits**. Run `npm ci && npm run build && npm test` here, review the generated diff/version and run the real-Claude host drill before claiming the animation is deployed. Do not hand-edit the generated bundle as a substitute for rebuilding.

## Card v23: Shared picker refresh

Rebuilt the bundled card after the shared provider picker gained conditional web
message recipient fields. The web form shows a required email destination only
for Outlook, Zoom or Webex; Slack uses its selected channel. The card's helper
copy describes the selected account or Slack channel rather than implying every
provider sends as the person's own account. No new permissions or actions.

## Card v22: Setup and evidence-first actions

Today, Projects, Reviews and Setup are the primary destinations. Header help opens Support.
Setup uses the authorized workspace's source summary, offers the existing Sources web page for
connection details and fixes, and links Connected assistants for connection management. People
shows administrator guidance; it does not infer administrative privileges from a read grant.
Return from the web and use Refresh for a new authorized workspace read. Changing scopes still
requires the existing consent/reconnect flow. Unknown source counts do not imply setup is complete.

Finding evidence is folded above action forms. Project/review/support rows are full navigation
targets with native named buttons; sends, saves and decisions keep explicit controls. A late
same-account host snapshot cannot discard an open form. A changed organization or person still
clears old content. These behaviors are covered by `tests/setup-pilot.spec.mjs` alongside the
existing retry, permission and account-switch regressions. See
`docs/evidence/pr89-card-ux-2026-11-10.md` for validation and outstanding real-host gates.

The open_ondatrace tool returns saved findings, the caller's support cases, and reviewed product help.
Its MCP Apps metadata links to a static self-contained UI resource in the Python package.
The card reads evidence, prepares frozen review drafts, files support cases, reads private case
conversations and adds product details with stable retry IDs. It also searches help and opens the
authenticated review page. It uses the existing member authorization and read/suggest scopes.

Project approvals, review publication and support resolution continue through the checked web
action paths. Card writes save pending drafts, support intake and customer details. A failed or read-only connection preserves an honest error state.
Unknown or changed organization context cannot silently receive a form meant for another team.

## Build and test

Run npm ci, then npm run build in this directory. The build writes
../../src/pmo_agents/mcp_app.html, which is committed so the Python deployment needs no Node runtime.
The build uses the official MCP Apps SDK, includes no external runtime assets, and drops protocol
console output to avoid logging source data.

Run npx playwright install --with-deps chromium followed by npm test.
The tests use a sandboxed mock MCP host and synthetic records. They cover evidence escaping,
read-only grants, unexpected message sources, organization changes and a response lost after saving.
The tests do not exercise a real Claude workspace. Validate the deployed connector there before
promising host-specific behavior.

An alternate Chromium executable can be supplied using MCP_TEST_CHROMIUM for restricted local
environments. CI uses the Playwright-managed browser. No provider key is needed for these tests.

The workspace also displays assistant-triage backlog/age and whether server analysis is disabled. An explicit button requests a three-source review in the host conversation when text messaging is supported. It does not call a model or claim completion from the card. See `docs/implementation/assistant-triage-runbook.md` for source access, leases and limitations.

The Reviews tab prepares frozen drafts and reopens published revisions by the same IDs as the browser. Publication stays in the explicit web confirmation flow. PDF links download the selected revision after current access checks. Account/organization changes clear old drafts and details; late responses cannot restore a prior context. See `docs/implementation/portfolio-review-runbook.md`.

Support conversations use bounded 20-event pages and reporter-only access. Drafts/retry identities stay with their case and clear on account/organization changes. Case text is inert; operator delivery references are excluded. See `docs/implementation/support-conversation-runbook.md`.

## Website demo styling

The workspace shares the palette, Bricolage Grotesque/IBM Plex typography, compact navigation,
severity markers, pills, project chips and evidence panels of `ondatrace.com/try/`.
The current compass O mark replaces the demo's older wheel. All cards use compact top
navigation, and the host's light/dark theme takes precedence. Counts describe the visible
attention snapshot, pending source updates and current review page; they are not portfolio totals.

The build embeds the existing OFL-licensed brand fonts from `webapp/static/fonts` as data URLs.
No font service, external image, model call or new network domain is needed. Hosts that restrict
embedded fonts still have system font fallbacks. The browser fixture permits only data fonts,
inline bundled code/styles and no connections. Host-specific layout and CSP still need a real
Claude workspace check before the pilot.

## Focused task views

Speed to the next action takes priority over reproducing the website dashboard. Today starts with
three items in the server's priority order, one review action each; Show more reveals the rest of
the same saved snapshot without a tool/model call. Source backlog remains visible as a short
Today-only disclosure. Counts and the persistent dashboard rail are removed.

Opening evidence, a review or a support case replaces its list. Back returns to the list. New review
and Report an issue open separate forms; unrelated forms stay out of the reader. Evidence links
open the exact authenticated Today item for human review. Case history and long messages disclose
on demand. Caller identity, stored record times, permission limits, retry receipts and human-only
actions remain accessible. A late read or saved support reply cannot take over a section the user
left. The first Today action is tested within the first 500 pixels of a 360-pixel-wide card.

## Source warning and downstream impact

Item details show the server's optional next step while keeping the reason visible. How Ondatrace connected this folds the server's explanation steps behind a keyboard-accessible summary with a count. From evidence, Inference and Policy remain distinct; unknown bases are Unclassified. These are saved explanations, not new analysis or instructions to the card. Missing fields add no empty section, and all text remains inert.

When the saved Today snapshot reports `source_health.evidence_complete === false`, Today shows a short warning above the
findings, with which sources are behind folded under "Which sources" (reason and last good check, never raw provider errors).
The disclosure includes Open Sources for the current organization's authenticated Sources page; it does not reconnect or change a source. Projects offers the same action when sources need attention.
An open date proposal's detail adds "Other projects this could affect" from the server's `downstream_impact`: target dates
and open milestones a proposed date would newly squeeze in linked projects, plus the server's reminder that it compares
dates only. Both are plain text from saved records, make no tool or model call, and are absent when the server sends nothing.
Browser tests cover the warning, folding, inert hostile text and a 360px card.


## Projects and shared UI

Projects reads `list_projects` and `get_project_status`. The same card can start from a direct project-status result after
verifying its identity against the current workspace. Milestones, readable counts, stale-source/report warnings and evidence
come from saved records. Previous views retain only load timestamps; optional `since` reads recorded decisions afterwards.
Account changes clear all project data, and late reads cannot take over navigation. `ui.js` holds safe text, evidence,
source-health, timestamps and labels shared by Today and Projects. See `docs/implementation/mcp-project-card.md`.

## Today rows

A row shows the headline, the reason, and one button that opens the item. "Next: ..." is added under the reason only for a
finding whose next step the server wrote; proposals, decisions, findings awaiting recheck and a step that repeats the reason
show the reason alone. Buttons are "Review finding", "Review change" and "Review decision": opening never records anything.
See `tests/today-rows.spec.mjs`.

Smartsheet findings offer **Check Smartsheet access**. The live read uses the PM's own matching
account. Read-only and locked-row states route to a reviewed update request for a known editor.
The source check never grants an external write. Source permission fields distinguish editing in
Smartsheet from the connector's supported actions.
