# Assistant tool changelog (MCP contract)

## `b310488d341d` - 2026-11-16

Saved notes stay private to the author through plan changes. A portfolio read identifies whether it covers personal or shared sources. On Team, the author can share an eligible finding with designated leaders from Today. Refresh the assistant tool list for the updated descriptions.

## `dd2808143fb6` - 2026-11-16

A free account's Claude can now set up the person's project, so nobody has to name one before Claude is connected.

- **New tool `create_project`** (suggest; argument `name`, 1 to 120 characters). Free accounts only, and only the
  workspace's owner: it creates the one project the free plan tracks, after the person agrees to the name Claude
  suggested. When a project already exists nothing is created and the refusal names it. A team organization gets a
  refusal that says projects are added in Ondatrace. Hourly limit 5. Additive: no existing tool changed.
- **Server instructions and the `check_my_project` prompt**: when `list_projects` is empty on a free account, suggest
  a project from the person's tools and call `create_project` once they agree.
- **Approval page**: Suggest starts ticked (it was off), with a line saying it lets Claude set up the project and save
  updates. Unticking it still grants reading only. The Suggest description now mentions setting up the project.
- **Web**: a confirmed free signup lands on the Claude steps instead of the "name your project" form, and the
  welcome page, Today and the Projects page all show the same one prompt.

Refresh the tool list. Report the new tool to the Claude directory listing together with `27f1fe9a54c1` (not yet
reported). Not yet checked in a real Claude host.

## `27f1fe9a54c1` - 2026-11-15

Ondatrace is now described as what it is: the place your own Claude saves updates from the tools you connected
there, and where it files its review. Ondatrace connects to none of those tools itself, and sends nothing for you.

- **Server instructions** rewritten: the usual loop (`list_projects`, `submit_host_evidence`, `read_portfolio_sources`,
  `submit_portfolio_findings`), ask before saving source text, and sending a message or invitation is the assistant's
  own job with the person's connectors, after they approve a draft.
- **New prompt `check_my_project`** (optional project name): one request that runs that whole loop. Prompts are not
  tools, so the tool list is unchanged by it.
- **`submit_host_evidence`**: `provider` is now the tool's own name in a word or two (gmail, outlook, drive, asana,
  linear, notion, zoom and so on, up to 30 characters). Known names map onto the stored groups; any other name is kept
  at the front of the note and shown as "Asana (saved by Claude)" on the finding's evidence. The argument was already a
  plain string, so no call that worked before fails. No migration.
- **`read_portfolio_sources`, `get_source_health`**: descriptions say the sources are the updates Claude saved.
- **`submit_portfolio_findings`**: when findings are not accepted for a reason other than a rule hold-back, the result
  carries `not_accepted_help` saying what to check (labels, threat fields, a new request_id). Additive.
- **Free (Lite) accounts** may now also call `schedule_review` and `propose_change` (both suggest-only, for the person
  themself). Their refusal text lists what a free account can do. `open_ondatrace` reports no server analysis and no
  triage for free accounts.
- **Card v31** (new address `workspace-v31.html`; the classifier shows this as breaking because the address changed,
  as for earlier card versions): the Sources button reads "How to connect tools in Claude"; with nothing to send
  from, the message and meeting forms tell the person to ask their own Claude; the setup tab says tools connect in
  Claude. A connection made before this deploy keeps the old card until it is disconnected and connected again.
Refresh the tool list. Report this to the Claude directory listing: the data-handling change (updates saved by the
person's own Claude, nothing read from their tools by Ondatrace) and the new prompt. Not yet checked in a real Claude host.

## Behavior note - 2026-11-14 (contract `9a023774c9e0` unchanged)

Free (Lite) accounts now run entirely on the person's own Claude. A Lite account's assistant may call
`submit_portfolio_findings` and `rate_item` (both suggest-only, as before for Team). On Lite, a note saved with
`submit_host_evidence` also goes into that project's memory as source evidence, where `read_portfolio_sources`
reads it; a Lite account is one person, so nobody else can see it. Deleting the note removes that copy too. Team
notes are unchanged: private to the submitter and outside shared findings. No tool name, argument, description or
permission changed. Report this data-handling change to the Claude directory listing.

## `9a023774c9e0` - 2026-11-14

Two new tools let a member's own assistant do the cross-project review that Ondatrace's server AI did, so the
analysis runs on the member's Claude plan. `read_portfolio_sources` (read) returns the review rules, the approved
record, the organization-wide sources with labels, the findings already open, remembered facts and a snapshot id.
`submit_portfolio_findings` (suggest) files one report against that snapshot. The report goes through the same
checks in code as the server's own: uncited or repeated findings, record-keeping remarks, dates that are not at
risk and concerns where nothing is broken yet are held back, and the counts come back in the response. A report
against sources that changed since the read is refused. Both need Portfolio access; neither approves anything or
changes a project value; Lite accounts cannot file. Additive: no existing tool, argument or permission changes.
Refresh the tool list. Not yet checked in a real Claude host.

## `7ac1a52fd429` - 2026-11-12

Card v30 changes how a project's page reads, and nothing else. Health, milestone status, risk severity and
the kind of each attention item are shown as plain words ("At risk", "Follow-through on a decision") and
never as internal labels such as `outcome_follow_up`. Target and milestone dates read "December 21, 2026"
where they read `2026-12-21`. A project with no status report says so, where it said "Status recorded Time
unavailable". No tool, argument, permission or returned value changes; this is the card's presentation only
(CARD-07 to CARD-09 in the card backlog). The address changes so hosts fetch the new card; a connection made
before this deploy keeps the old card until it is disconnected and connected again.

## `e049f41c8d13` - 2026-11-12

Every tool's title is now also set inside its annotations (`annotations.title`), which is where the Claude
directory's submission check reads it; the top-level title is unchanged. `add_support_case_detail` now says
that it writes to Ondatrace's own support cases and not an outside API. The read-only, destructive, idempotent
and open-world hints are unchanged, as are all arguments and behavior. Refresh the tool list.

## `2e59608909c3` - 2026-11-12

Card v29 changes wording only. When the suggested next step is a date change and there are people to check
with, its reason now names them: the date is the project manager's to change, others depend on it, so reach
out to them first. The date form says the same above its list of people, and adds that saving does not have
to wait for a reply. No tool arguments, permissions or behavior change. The address changes so hosts fetch
the new card; a connection made before this deploy keeps the old card until it is disconnected and connected
again. Not yet checked in a real Claude host.

## `51248c922bcf` - 2026-11-12

Card v28 shows the action worth doing first at the top of a finding's actions, in a bordered box labelled
"Suggested next step" with a one-line reason, and puts "Other things you can do" over the rest. The server
picks it by rule, with no model call: a date it can suggest comes first; otherwise, when a date still needs
confirming and nobody has been asked, asking comes first; otherwise nothing is promoted and the order is
unchanged. `get_attention_item` returns the choice as `recommended_action`. No tool arguments or permissions
change. The address changes so hosts fetch the new card; a connection made before this deploy keeps the old
card until it is disconnected and connected again. Not yet checked in a real Claude host.

## `6e6befb0ba9e` - 2026-11-12

Card v27 makes changing a target date from a finding one step. The form now opens at the top of the
card with the finding's headline and reason inside it, lists the people worth checking with first
(whoever approved the change the finding follows, managers of the other projects on it, and authors of
its evidence), and fills in a suggested date when there is a basis for one: a proposed change already
waiting on Today, or the number of days the work it waits on moved. Picking a date checks linked
projects straight away, so the Preview button is gone and Save is the only click; nothing is saved
before it. `get_attention_item` returns the new `suggested_date`, `suggested_reason` and `align_with`
values for the card. No tool arguments or permissions change. The address changes so hosts fetch the
new card; a connected assistant may need reconnecting to see it. Not yet checked in a real Claude host.

## `88aff132e069` - 2026-11-11

`list_projects` now leaves out closed projects unless it is called with the new optional
`include_closed` argument, and each project carries a `lifecycle` value. A closed project can still
be opened by name with `get_project_status`. `add_signal` now says plainly that its note is visible
to the whole organization and that material from another connector belongs in the private
`submit_host_evidence` tool, only when the person asks. Every tool also has a short title for tool
lists and permission prompts (titles are not part of this snapshot). Refresh the tool list. Not yet
checked in a real Claude or ChatGPT host.

## `9782dc5c73f4` - 2026-11-11

Card v26 makes its motion visible: an opened finding or its evidence rises into place over about half
a second, and going back to the list settles in over about a third of a second. It also carries the
Today link to completed suggestion history. Reduced motion still gets no animation. The address
changes so hosts fetch the new card; a connected assistant may need reconnecting to see it. No tool
arguments, permissions or behavior change. Not yet checked in a real Claude host.

## `d1979ff8ee08` - 2026-11-11

Three new tools let a person hand Ondatrace a short note from a source they connected in Claude or
ChatGPT: `submit_host_evidence`, `list_host_evidence` and `delete_host_evidence`. A note is private to
the person who submitted it, marked unverified, never added to Today or shared with the team, and
deleted after 30 days (migration 190). `delete_host_evidence` is the one removal the assistant can
call; it only removes the caller's own note and is marked destructive. Card v25 carries the reverse
Today zoom; the address changes so hosts fetch it. Refresh the tool list. Not yet checked in a real
Claude or ChatGPT host.

## `d202c44493db` - 2026-11-11

Card v24 is the first shipped bundle rebuilt from the motion source changes: an opened detail or
evidence view fades and lifts in over about 250 ms inside the card, and does nothing when the
person has asked for reduced motion. The address changes so hosts fetch the new card. No tool
arguments, permissions or behavior change. Not yet checked in a real Claude host.

## `68e26b6c1782` - 2026-11-11

Card v23 is already the current resource in the server; this entry brings the committed
contract snapshot up to date. Clients should refresh their tool list for the changed
interactive-card resource address. No tool arguments, permissions or behavior are
changed by this snapshot correction.

## `a294c320c53e` - 2026-11-10

Card v22 adds Setup and moves Support to header help. Findings put folded evidence before actions;
Projects, Reviews and Support have quiet clickable navigation rows. Setup links to source recovery
and Connected assistants without granting permissions. Preview retains its missing-Decide explanation.
A late same-account host snapshot cannot discard an open finding; account changes still clear old data.
Earlier card addresses continue to return the current card. No tool arguments or action permissions change.
Refresh the tool list to advertise the new card address. Real-Claude acceptance remains outstanding.

## `52abc1fb0109` - 2026-11-10

Card v21 makes "Ask someone to confirm the date" an email or chat message from the person's own account, with a search of known people for the recipient. A task in Ondatrace stays available as the alternative inside it. Chats holding an earlier card address get the current card.

## `87fea15d83ee` - 2026-11-10

Card v20 compares a Jira ticket’s last imported due date with the approved date for that task. The PM can send a reviewed date check and record the reply. A later matching Jira import or a recorded explanation resolves the discrepancy. Refresh the tools list to record replies.

## `2508bde72054` - 2026-11-10

Card v19 starts follow-up messages in plain words, like meeting invites: `get_attention_item` returns `message_draft` with a subject and body that leave out Ondatrace and its reasoning. The request to a Smartsheet editor no longer quotes the finding. Chats holding an earlier card address get the current card.

## `608b27f3292e` - 2026-11-10

Card v18 adds an address picker to "Set up a meeting": search the organization, project team and stakeholders, and the people on your own synced emails and meetings. The invite no longer mentions Ondatrace or how it reached the finding; it says what needs discussing in plain words, and the Zoom or Webex path starts from the same text. Chats holding an earlier card address get the current card.

## `59f04726884d` - 2026-11-10

Card v17 adds "Set up a meeting". Ondatrace fills in who to invite and what the invite says, then `calendar_invite_link` opens a new, unsaved event in the person's own Outlook or Google Calendar, where they check availability and send it. Ondatrace creates and sends nothing. Creating a meeting directly in Zoom or Webex moves under it as "Already know the time?". The date edit now says the target date is stored only in Ondatrace, and its preview shows old date, new date, how many linked projects were checked and what happens on save. Chats holding an earlier card address get the current card.

## `f1f7a41771ff` - 2026-11-10

Card v16 adds a live Smartsheet permission note and reviewed requests to known editors. The sending-account dropdown includes bundled provider icons with keyboard navigation, and Slack destinations use channel names when available. Claude’s larger finding context, action descriptions and earlier-address card compatibility are included. Refresh tools for the new access-check tool.

## `2b2f0bd6a7fc` - 2026-11-10

Card v15 explains each finding action before it is opened, under a "What you can do" heading. Each line says what the action changes, where, and that nothing happens until the person confirms inside it. The forecast form shows the current Ondatrace forecast and keeps Preview disabled until a different date is picked. It labels the preview and save as steps 1 and 2, and says the project tools are not changed. "Request a date check" is now "Ask someone to confirm the date". The web finding page shows the same context block as the card, without the dates it already lists. Chats holding an earlier card address get the current card.

## `bceed8337b8b` - 2026-11-10

Card v14 shows a finding's reason in large type, followed by a short context section. The context says what kind of check it is, the decision it follows up (who decided what, and when), what Ondatrace expected compared with what the sources last showed, why a recheck is needed, when the finding was first and last seen, and which sources it rests on. `get_attention_item` returns these lines as `context` for findings. Chats still holding an earlier card address get the current card, so nothing needs refreshing.

## `2bb1cd342300` - 2026-11-10

Card v13 adds Schedule and invite for the caller’s Zoom and Webex host accounts. Manager, Decide, source access and the pilot allowlist are checked by the scheduling operation. Zoom invitations use Team Chat. Webex requests native email invitations. Each meeting and invitation attempt has a durable receipt. Refresh tools and open a new card.

## `cd4f96379d90` - 2026-11-10

Card v12 can also send the follow-up as a Zoom Team Chat or Webex direct message from the person's own Zoom or Webex connection, to the recipient's email address. Zoom messages are limited to 1,024 characters and Webex to 7,000. A definite refusal by Zoom or Webex (for example a connection made before sending was allowed) leaves the draft unsent so it can be sent again after reconnecting. Refresh tools and open a new card.

## `084a90e7270f` - 2026-11-10

Card v11 sends the visible email or Slack message with one Send click. The selected sender, destination and editable message stay visible together. Refresh tools and open a new card.

## `de79ad95c633` - 2026-11-10

Card v10 combines product help with Support and explains portfolio reviews. Findings offer visible action buttons, including a reviewed email or Slack draft and Send. Sending uses a private draft and a committed single-send receipt. Saves and sends can be restricted to an organization allowlist. Refresh tools and open a new card.

## `4dd1255542aa` - 2026-11-10

Card v9 offers assigned project managers an internal forecast preview and save. Date checks use an in-app shared follow-up and recheck the recipient's evidence access. Refresh the connector tools and open a new card.

## `6fa498a5360d` - 2026-11-10

Today uses larger finding headlines and shows the full reason and next step. Refresh the tools list and open a new card for `workspace-v8.html`.

## `ce8234373b85` — 2026-11-10

Card resource changes to `ui://ondatrace/workspace-v7.html` so hosts fetch the new Today rows. A row keeps its reason and adds "Next: ..." only for a finding whose next step the server wrote; findings say Review finding and decisions Review decision. No tool arguments, permissions or writes change. Refresh the tools list and open a new card to receive this version.

## `cb01b4a7516f` — 2026-11-10

Card resource changes to `ui://ondatrace/workspace-v6.html`. Item details in Today and Projects now show an available next step and a folded explanation, with From evidence, Inference and Policy labels. Unknown labels remain Unclassified; source text is inert. Answers without these optional fields still render. No tool arguments, permissions or writes change. Refresh the tools list and open a new card to receive this version.

## `d4bf1d70d019` — 2026-11-09

Card resource changes to `ui://ondatrace/workspace-v5.html` so hosts fetch the source-warning action. Today and Projects offer Open Sources inside the folded source details, opening the current organization's authenticated Sources page. No tool arguments, permissions or writes change. Refresh the tools list and open a new card to receive this version.


What connected assistants can call, and every change to it, newest first. The committed snapshot
[`mcp-contract/tools.json`](mcp-contract/tools.json) is the exact `tools/list` surface (arguments, return schema, hints,
card resource, descriptions); [tool contracts](mcp-tool-contracts.md) explains what each tool does, [examples](mcp-contract/examples.json) show a real request and response for every
tool, and the [error glossary](mcp-errors.md) covers refusals. Each entry is headed by
the **contract version**: twelve hex characters derived from the snapshot.

## Why this exists

A connected Claude keeps its own cached copy of the tool list (real-Claude drill, 2026-11-08). After a release changes
the tools, people have to use **"Refresh tools list"** in the connector menu, or disconnect and reconnect, before Claude
uses the new shape. Until then, its calls can be refused by argument validation or simply skip a new field. Every change
therefore has to be noticed, classified and passed on to partners.

## How a change is classified

`python -m scripts.mcp_contract` compares the live server with the snapshot:

- **Breaking**: a call that worked can now fail or mean something else. A tool or argument was removed, an argument became
  required, a type or allowed value was dropped, a return schema or hint changed, a constraint changed. Constraint changes
  are flagged for a person to judge.
- **Additive**: old calls keep working; refresh to use the new part. Examples: a new tool, a new optional argument, a
  newly accepted type or value.
- **Wording**: descriptions only. No call breaks, but the assistant reads descriptions to decide what to call, so wording
  can change behavior. Note it and keep wording changes deliberate.

`tests/test_mcp_contract.py` fails CI when the tools differ from the snapshot or this file lacks the current version.

## Making a change

1. Change the tools. Run `python -m scripts.mcp_contract` to see the classified differences.
2. Run `python -m scripts.mcp_contract --update` and commit the new snapshot. Re-record examples with
   `python -m scripts.mcp_examples` (uses the test database; nothing is kept).
3. Add an entry here headed by the printed version, giving the level and the partner action.
4. **Breaking**: prefer an additive path instead (a new optional argument or a new tool, old one kept for a release). If it
   must break, tell each connected organization before the deploy and include the refresh step. For **additive**, mention it
   in the next partner update. **Wording** needs no notice.

Tool names and required arguments are also pinned by `tests/test_mcp_server.py`; the two checks agree by design.

## Entries

### `6c6db4483c28` — 2026-11-09 — refresh the corrected card resource

The card resource is now `workspace-v4.html` so hosts do not reuse a cached v3 card that predates
the latest Claude result-wrapper parsing fix. Tool names, inputs and permission checks are
unchanged. Refresh the connector's tool list, then open a fresh chat and review a proposed change
from Today. This cache refresh does not require granting Decide again to an already-authorized
connection.

### `ae529689f853` — 2026-11-09 — decision receipt and identity hardening

The app-only decision path now refuses missing expected organization/user IDs as well as stale
ones. The schema retains optional defaults to return a controlled refusal to older callers;
callers must supply both displayed IDs for a successful decision. This tightens formerly accepted
app-only calls; the feature remains off by default. The card validates the matching proposal/status
receipt, preserves saved decisions through refresh failures, and ignores a former user's result
when the refresh discovers an account switch. Generic replay replies are acknowledged as already
recorded rather than guessed to be an approval.

The card resource changed to `workspace-v3.html` to avoid a cached, unhardened copy. Refresh the
connector's tool list and start a fresh chat; no new decision access is granted by this release.

### `0d3a4280e64f` — 2026-11-09 — approve or decline from the card (additive, off by default)

Classification: additive; the contract checker lists the changed output record as "breaking (review)" because it cannot tell an
added optional field from a changed one, and a person reviewed it: `open_ondatrace` gained one optional boolean, `can_decide`.
New tool `decide_proposal(proposal_id, decision, expected_org_id?, expected_user_id?)`, marked `visibility: ["app"]` so a host
that honors it never offers it to the model. It needs a new permission, `decide`, which the person ticks on the approval page and
which exists only while `MCP_DECIDE_ENABLED` is on for the deployment (off by default). Same rules as the web Today page.
Tell partners: nothing changes unless they opt in; to use it, Disconnect then Connect and tick Decide.

### `fe61d59e1017` — 2026-11-09 — card resource renamed to `workspace-v2.html` (arguments unchanged)

Classification: non-breaking. No tool, argument or return shape changed. The interactive card's resource address changed from
`ui://ondatrace/workspace-v1.html` to `workspace-v2.html` so hosts that cached the old card fetch the current one (a real Claude
host kept showing a stale card, stuck on "Connecting"). Tell partners: "Refresh tools list", then open a new chat.

### `59833de14705` — 2026-11-09 — HTTP permission challenges (tool schemas unchanged)

- Explicit `2025-11-25`/`2026-07-28` HTTP requests receive a standard 403 scope challenge when a read-only grant calls
  a suggest tool. Fresh human consent and a newly issued token are required; declining preserves reads. Customer
  policy restrictions return a permanent refusal instead of an unresolvable consent prompt.
- Older/headerless clients retain JSON refusals and reconnect guidance. All scope denials still run the existing audit
  wrapper. No schema migration, tool-list refresh or new approval permission is introduced.
- **Partner action:** supporting clients should handle the OAuth challenge and bounded reauthorization; other clients
  reconnect as before. Real-host acceptance remains open. See [permission upgrades](mcp-scope-upgrade.md).

### `59833de14705` — 2026-11-08 — additive explicit retry IDs

- `add_signal`, `rate_item` and `schedule_review` accept optional `request_id` UUIDs for 24-hour retry suppression across reconnects and instances. The same successful ID with changed arguments is refused; a new UUID means an intentional new action. Existing callers retain the ten-minute identical-call guard.
- Response shapes, required arguments, scopes and approval boundaries are unchanged. Retries still count against quotas and return `duplicate` rather than a cached result.
- **Partner action:** refresh the connector tool list to discover the optional argument. Reuse the same ID and payload after interruption; check the saved action before retrying outside the window.

### `5fd2e8d98e97` — 2026-11-08 — decoded response contracts

- Record decoded JSON payload schemas for all 26 tools alongside the SDK transport wrapper. Recorded responses are validated before anonymization; committed request and response examples are checked in CI.
- Flag decoded payload changes and complex union constraint changes for compatibility review. This adds contract coverage without changing the tool responses.
- **Partner action:** none for these checks; refresh the tool list for the project-card release below.

### `9a2aaed8b3fb` — 2026-11-08 — additive project card and privacy corrections

- `get_project_status` gains optional `since`, `changes_before`, and `changes_until`, and advertises the shared interactive
  resource. Existing calls remain valid. Its JSON gains project snapshot version 1, milestones, readable counts, evidence
  handles, stale flags and paged recorded changes. Text-only clients receive the same saved records.
- `list_projects` and `get_attention_item` responses identify the actual organization and viewer, so a card can reject an
  account mismatch. Risk/issue counts now exclude unreadable source evidence in both list and detail.
- Security fixes since `893e248`: duplicate proposal matching preserves source audiences; linked proposal rationales are
  independently authorized; evidence attachment is locked against approval; protected retries commit mutations with audit
  records; personal quotas and retry flags are scoped to the organization.
- **Partner action:** refresh the connector's tools list or reconnect to discover the optional arguments and direct project
  card. No new scope, tool or approval permission is introduced. Project-card real-host acceptance remains open.


### `24cb7ea5902d` — 2026-11-08 — baseline (26 tools)

First recorded snapshot. No change from what was deployed with `893e248`.

- Read (16): `open_ondatrace`, `what_needs_attention`, `get_attention_item`, `get_decision_history`, `get_source_health`,
  `list_projects`, `get_project_status`, `get_fact_history`, `get_product_help`, `get_my_support_cases`, `get_support_case`,
  `list_portfolio_reviews`, `get_portfolio_review`, `get_latest_portfolio_review`, `get_triage_status`, `get_triage_targets`.
- Suggest (10): `add_signal`, `rate_item`, `propose_change`, `schedule_review`, `create_support_case`,
  `add_support_case_detail`, `prepare_portfolio_review`, `claim_triage_updates`, `read_triage_chunk`, `submit_triage_result`.
- Recent changes before snapshots were recorded: `propose_change` gained optional `evidence_signal_ids` (additive, `0489305`).
  `get_decision_history` and `get_source_health` were new tools on 2026-11-07 (additive). Partners
  connected before 2026-11-08 should refresh the tools list once.
