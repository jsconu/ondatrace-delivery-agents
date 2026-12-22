# Ondatrace Delivery Agents

[![Ondatrace Delivery Agents filtered downloads](https://raw.githubusercontent.com/jsconu/Ondatrace-Overview/master/ai-skills/agents-downloads.svg)](https://github.com/jsconu/Ondatrace-Overview#ai-skill-downloads "GitHub file downloads with likely bulk tests excluded")

Ondatrace Delivery Agents help teams spot a slipped deadline in one project before it breaks a commitment in another. They bring together project updates, decisions and their sources so a PM can see what changed and who needs to act.

**Using ChatGPT, Gemini or Grok?** [Try a sample delivery review](docs/OTHER_ASSISTANTS.md) or [install the ChatGPT preview](chatgpt/README.md).

**[Try the interactive demo](https://ondatrace.com/try/)** · [Compare three setup options](#three-ways-to-use-it) · [Download the shared-folder skill](#download-and-set-up) · [Self-host](#self-hosting) · [Contribute](#contributing)

## Start with a concrete example

In the fictional sample week, Acme has been promised single sign-on in 14 days. The portal plan in Smartsheet is green. In Jira, the work it depends on moved from Sprint 23 to Sprint 25, which ends in 22 days.

**What would you tell the customer?** Follow the evidence for ticket `PLAT-412`. The new sprint ends eight days after the promise. Before changing the customer date, ask engineering whether it can deliver sign-on earlier and identify who can approve a revised commitment.

**Want to come back to this demo?** Click **☆ Star** [at the top of the repository](https://github.com/jsconu/ondatrace-delivery-agents) or bookmark this page. For release alerts, choose **Watch > Custom > Releases** on GitHub.

## Three ways to use it

Start with the **shared folder** if your team already uses Claude and SharePoint. Choose **hosted** if you want Ondatrace to operate the app, or **self-hosted** if your team needs to run it on your infrastructure. Working on your own? Try [PMO Skills](https://github.com/jsconu/pmo-skills).

| | Shared-folder Delivery Agents | Hosted Delivery Agents | Self-hosted Delivery Agents |
|---|---|---|---|
| **Who it's for** | A PMO leader and their project managers | Your team | Your team, on your own servers |
| **Why choose it** | You want shared project memory and portfolio views without a server, an Ondatrace account or IT work beyond a SharePoint site | You want the full product (server-run checks, alerts, roles enforced by the app, live dashboards) without running anything | Your data must stay on infrastructure you control, and you have someone to run it |
| **What you do** | Everyone uploads one Claude skill; the leader follows a guided setup in SharePoint ([below](#shared-folder-delivery-agents-skill)) | Email [ondatrace@ondatrace.com](mailto:ondatrace@ondatrace.com?subject=Hosted%20Delivery%20Agents); we arrange hosting, provision your workspace and provide the MCP connector address and setup instructions | Run this repository and a PostgreSQL database yourself ([Self-hosting](#self-hosting)) |
| **Shared team memory** | Yes, in Markdown files: each PM's context graph and the leader's portfolio graph | Yes | Yes |
| **Who sees what** | Each PM sees only their own folder; the leader sees only what PMs approve to share. SharePoint permissions protect the folders; the skill's rules do the rest | Enforced by the app (Org Membership, Project Scope, leader takeaways) | Enforced by the app |
| **What runs on its own** | Scheduled reviews through Claude's scheduled tasks: each PM's morning update and the leader's weekly collection. Anything saved or shared waits for that person's OK | Scheduled source checks, alerts and weekly drafts | Same as hosted, on your servers |
| **Where your data lives** | Your SharePoint site, processed by your own Claude | Ondatrace's hosted service ([privacy notice](https://ondatrace.com/privacy/)) | Your own database and servers |
| **Who runs updates, backups and security** | Your organization's SharePoint settings | Ondatrace | You |
| **Cost** | Free skill (AGPL-3.0); your Claude and Microsoft 365 plans | Hosting requires a fee; email [ondatrace@ondatrace.com](mailto:ondatrace@ondatrace.com?subject=Hosted%20Delivery%20Agents) for pricing. The AI work runs on your own Claude plan | Free software (AGPL-3.0); you pay for your own hosting and AI usage |

The team options run in Claude. For the hosted and self-hosted apps, plan on a paid Claude subscription. For the shared-folder skill, check that your Claude plan includes custom skills and the Microsoft 365 connector.

[Set up the shared folder](#download-and-set-up) · [Ask about hosting and fees](mailto:ondatrace@ondatrace.com?subject=Hosted%20Delivery%20Agents) · [Read the self-hosting guide](#self-hosting)

## Product and architecture

- License: [GNU AGPL-3.0](LICENSE). If you run a modified version as a network service, you must offer its source to that service's users.
- Privacy rules for anyone working on this code: [AGENTS.md](AGENTS.md)

| Capability | Where to inspect it |
| --- | --- |
| Agent behavior and evidence-backed decisions | [Source](src) · [How the agents handle evidence](#management-loop) |
| MCP integration and human approval boundaries | [MCP server](#mcp-server) |
| Automated validation | [Tests](tests) · [CI workflows](.github/workflows) |
| Evaluation and benchmarking | [Benchmarks](benchmarks) |
| Deployment and data control | [Self-hosting](#self-hosting) · [Security policy](SECURITY.md) |

The demo and evaluation fixtures illustrate intended behavior. They do not establish independent customer adoption, measured time savings or production reliability.

Use your existing project tools to record work. Ondatrace compares those records across projects, highlights conflicting evidence and tracks what happens after a decision. Check [current integration limits](#scope) before planning a rollout.

### Source-first design

Teams should not need to build a pristine project model before the agents can help.

**Connect sources → discover work → resolve ambiguity → confirm structure → keep reconciling it.**

If Jira calls an initiative one name, email calls it another and meeting notes imply an undocumented dependency, the system preserves those signals and proposes a structure for human review. Confirmed identities and corrections can become durable organizational knowledge rather than recurring questions.

### Management loop

```text
Execution signals
      ↓
Evidence + source quality
      ↓
Findings / proposed changes
      ↓
Verified project state
      ↓
Cross-project impact + contradictions
      ↓
Management attention
      ↓
Decision / bounded action
      ↓
Outcome check
```

**An LLM is not the authorization layer.** Models can interpret, explain, draft and recommend. Deterministic rules, organization and source access boundaries, action policy and explicit review govern consequential actions.

[Product thesis](https://ondatrace.com/thesis/) · [Design decisions](https://ondatrace.com/decisions/) · [Architecture decision records](docs/adr)

### Product ownership and AI-assisted development

AI coding agents generate a significant amount of implementation. The founder owns product definition, domain modeling, prioritization, acceptance criteria, operating policies, architecture review, evaluation design and assessment of the resulting behavior.

The goal is to demonstrate that AI can help teams make better operational decisions, not simply produce more code or status reports. Real-world connector reliability, finding usefulness and measured time savings still require independent validation.

[How I build with AI coding agents](docs/AI_COLLABORATION.md)

## Shared-folder Delivery Agents skill

[Go straight to Claude setup](#download-and-set-up)

[![Skills CLI install](https://img.shields.io/badge/Skills_CLI-Install-0d9488)](https://github.com/vercel-labs/skills)

The shared-folder skill's canonical source is in the [Ondatrace website repository](https://github.com/jsconu/Ondatrace-Overview/tree/master/ai-skills/shared-memory/ondatrace-shared-memory). For supported agent environments with Node.js, install it via the Skills CLI:

```bash
npx skills@latest add jsconu/Ondatrace-Overview --skill ondatrace-shared-memory
```

This installs instructions and supporting resources, not the MCP server. The Claude web app uses the ZIP download below. Shared-folder workflows require authorized Microsoft 365/SharePoint access; installing the skill does not grant that access.

One Claude skill that gives a PMO shared project memory in SharePoint. It includes several agents in one: a setup guide, a project agent for each PM, a share-up step, a portfolio agent for the leader, and dashboards and portfolio views.

It carries the same reasoning as the hosted app, as agents Claude follows when asked:

| Agent | What it does |
|---|---|
| Setup and permissions | Roster, folders, SharePoint permissions, a practice run with fictional projects |
| Discover and capture | Finds the sources each PM allows and records updates with where each came from |
| Status | Off track, at risk, can't tell or on track, using the app's rules |
| Risk | Dependency chains, float, ownerless or blocked work, scope creep, reopened work, repeated slips |
| Insights | What a PM or leader should act on now, one per concern, remembered across sessions |
| Decisions | Proposed changes with a downstream check, contradictions, decisions, outcomes and follow-through |
| Follow-ups | Look again, snooze, date checks, forecasts, drafted messages and meetings |
| Reports and views | PM dashboards, portfolio views, weekly status, leader summary, retrospectives |
| Guidance | The people side on every next step, coaching and outside changes on request |
| Learning | Learns each person's working rules from their corrections, saved in their own file only with their approval; never edits the skill itself |

Not included: alerts, sending messages or writing to other tools, one-click connectors, live dashboards, and scores and badges.

### How it works

```
Ondatrace workspace/            leader only
  roster.md                     project managers, their folders and projects
  portfolio-graph.md            the leader's merged view across projects
  settings.md                   excluded topics, share-up rhythm, views
  reports/                      saved portfolio views
  pm-priya-shah/                Priya and the leader only
    context-graph.md            Priya's projects in full: dates, dependencies, decisions, risks, evidence
    shared-up.md                the items Priya approved for the leader (takeaways, no quotes)
    notes-from-leader.md        the leader's notes back to Priya
```

- **Project managers** keep their full project notes in their own context graph. Their Claude updates it from the sources they allow (named channels, folders, Jira projects, meeting series) and suggests what the leader should know. Nothing goes up without the PM's approval, word for word.
- **The leader's** Claude reads only the shared-up files, merges them into the portfolio graph, links risks across projects and flags contradictions between PMs. It never reads a PM's context graph. The leader can leave notes back.
- **Dashboard controls.** Ask Claude to open your project dashboard. Use the left sidebar to switch between Daily, Tasks, Suggestions, Schedule and Risks. Editing the same item in any tab updates its other appearances. Delay hides an item until the chosen day without moving its due date. Complete, dismiss, ignore or remove sends it to History, where you can filter by project and date, browse by month and restore it. Add personal working rules in Settings.
- **Autosave.** Applied edits, unfinished forms and filters stay with the same snapshot in supported personal artifact or browser storage. Check the save indicator before closing. If storage is unavailable, keep the dashboard open and copy your changes. Use a trusted device and follow your organization's storage policy.
- **SharePoint.** Use **Review changes** to copy applied edits into the original Claude chat and ask Claude to apply them. Check the readback before replacing the snapshot. The HTML dashboard does not sync directly to SharePoint. Direct, explicit edits in chat can save to your private files with your existing permissions. Scheduled drafts and sharing still require approval.
- **Views** are built on request as a page in the chat: a project dashboard for each PM, and a portfolio view for the leader with takeaways only. The guided setup offers defaults and helps each person choose the sections they want.

### Download and set up

1. Download [ondatrace-shared-memory.zip](https://ondatrace.com/ai-skills/shared-memory/ondatrace-shared-memory.zip) ([source](https://github.com/jsconu/Ondatrace-Overview/tree/master/ai-skills/shared-memory/ondatrace-shared-memory)).
2. In Claude, open [Plugins](https://claude.ai/plugins), choose **Add > Upload plugin** and upload the ZIP as it is. If your sidebar shows **Customize**, use **Customize > Skills > + > Create skill > Upload a skill**. Enable the skill. Your organization must allow custom skills.
3. Connect your organization's Microsoft 365 connector. Saving to SharePoint needs write tools turned on by your admin; without them, Claude gives you the text to paste in.
4. **Leader:** start a new chat and say *"Set up Ondatrace shared memory for my PMO."* Claude walks you through it one step at a time:
   - the roster (who your PMs are and which projects they run) and the topics that must never go in any file;
   - creating a private SharePoint site;
   - building the folders and files (Claude can create them, or you can, with each click explained);
   - locking the workspace folder to you and giving each PM their own folder, then reading the access lists back to check;
   - a practice run with fictional projects, and choosing your portfolio view.
5. **Each project manager:** install the same skill, then say *"Start my Ondatrace project folder: &lt;the link your leader sent&gt;."* Claude checks your access, builds your context graph with you and sets up your dashboard.

### Before you use real information

- Claude reads with each person's own Microsoft 365 access. The setup asks who should own the workspace, keeps reviews to the sources you list, and checks permissions from a second account. Whoever sets it up first could otherwise pull in more than the team should see.
- SharePoint, not the skill, enforces access. The leader can technically open every PM folder; the skill reads only what PMs share, but that is a rule, not a lock. SharePoint admins can open everything.
- Scheduled reviews run through Claude's scheduled tasks on each person's own Claude plan. They read and draft; anything saved to a file or shared up waits for that person's OK. There are no alerts or live dashboards, and views are snapshots.
- Check your organization's AI and data policies first. Your AI and storage providers process the data; the skill sends nothing to Ondatrace.
- SharePoint is the tested storage; other storage is untested.

## Self-hosting

Self-hosting runs the Delivery Agents web app and Claude connector on infrastructure you control. No Ondatrace-hosted account or hosting fee is required. It's a server application, so plan for someone to own updates, backups and security.

**You need**

- Python 3.13, or Docker using the included `Dockerfile`
- PostgreSQL 16
- A public HTTPS address for the app (for example `https://agents.yourcompany.com`). Claude reaches the connector over the internet, so `localhost` only works for local testing in the browser.

**Required settings** (environment variables; `.env.example` lists every option)

| Variable | Value |
|---|---|
| `DATABASE_URL` | Your PostgreSQL connection string |
| `APP_ENV` | `production` |
| `APP_BASE_URL` | The app's public HTTPS address |
| `ENCRYPTION_KEY` | Generate one with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` and keep it safe. Stored connector tokens can't be read without it. |
| `SERVER_AI_ENABLED` | `false` to run connector-only: the reasoning runs on each person's own Claude plan. Set `true` plus `ANTHROPIC_API_KEY` to let the server call the model itself. |

Optional: `SMTP_*` and `NOTIFICATION_FROM_EMAIL` for password-reset and notification email; the Slack, Google and Microsoft client IDs and secrets for direct connectors; `SENTRY_DSN` for crash reports. Stripe settings are only needed if you want to charge for access.

**Steps**

```bash
pip install .                                   # or: docker build -t delivery-agents .
python scripts/railway_predeploy.py             # applies database migrations (works on any host)
python -m webapp.cli provision-pilot --name "Your Team" --email you@yourcompany.com
                                                # creates your organization and first user and prints a temporary password
uvicorn webapp.main:app --host 0.0.0.0 --port 8000 --proxy-headers
python -m pmo_agents.worker --loop              # optional background worker: scheduled checks, digests, notifications
```

With Docker, run the same image twice: once as the web service (set `PORT`) and once with `SERVICE_ROLE=worker`. The image's `--forwarded-allow-ips` value is set for the hosted environment's proxy, so change it to match your own load balancer.

Then sign in at `https://your-address/login` and change the temporary password. In Claude, open **Settings → Connectors → Add custom connector**, name it Ondatrace and enter `https://your-address/mcp`. Authorize the connector using your own account and organization on your deployment.

The AGPL-3.0 license applies: if you change the code and let other people use it over a network, you must offer them your modified source.

Self-hosting is new. If a step doesn't work as written, [open an issue](https://github.com/jsconu/ondatrace-delivery-agents/issues).

### Hardening a self-hosted install

- Set `REQUIRE_MFA=true` so everyone signs in with an authenticator app.
- Set `SERVER_AI_ENABLED=false` unless you want the server itself to call a model. Connector-only
  installs send no workspace content to an AI provider; each person's Claude does the reasoning.
- Keep `ENCRYPTION_KEY` in a secret manager, separate from database backups. Connector tokens are
  encrypted with it. `scripts/rotate_encryption_key.py` re-encrypts stored tokens when you rotate it.
- Don't expose PostgreSQL to the internet, and serve the app only over HTTPS.
- Back up the database. `backup/offsite_backup.sh` encrypts each backup to an
  [age](https://age-encryption.org) public key before uploading it to S3-compatible storage, so the
  storage provider can't read it.
- Replace the Ondatrace-specific text: the terms of service (`webapp/terms.py`), support addresses
  (`SUPPORT_*` settings) and the welcome email (`src/pmo_agents/notifications/welcome.py`), which links
  to and loads images from ondatrace.com.
- Leave `SENTRY_DSN` empty unless you want crash reports sent to your own Sentry project. The app sends
  no usage data to Ondatrace.

## Security and privacy

Ondatrace Delivery Agents hold a team's project memory: commitments, decisions, risks and the short
notes people save from their tools. The code is built around a few rules (see [AGENTS.md](AGENTS.md)):

- **Your assistant reads your tools, not the server.** In the Claude connector, Claude reads Slack,
  email, Jira and other tools under your own access, and only when you ask. Ondatrace stores what you
  choose to save and never receives your logins to those tools.
- **People stay in control.** Findings and proposed changes need a person to approve them. Nothing is
  sent, scheduled or changed in another tool without someone pressing a button.
- **Secrets are encrypted.** Connector tokens and two-factor keys are encrypted with `ENCRYPTION_KEY`.
  Passwords are stored as salted hashes.
- **Logs stay content-free.** Error reports and logs are designed to leave out customer-defined names,
  identifiers and source content. Tests check this.
- **Synthetic data only.** Tests, fixtures and benchmarks use made-up data. Never use real customer
  content in issues, pull requests or tests.

To report a vulnerability, see [SECURITY.md](SECURITY.md).

## Questions about the hosted service

Hosted access is arranged by email at [ondatrace@ondatrace.com](mailto:ondatrace@ondatrace.com?subject=Hosted%20Delivery%20Agents). See the [privacy notice](https://ondatrace.com/privacy/) and [App trust and data flow](https://ondatrace.com/trust/).

**Who hosts it?** Railway hosts the app and its database. Google Workspace
sends Ondatrace's email (such as sign-in codes and password resets) and Sentry receives technical error
details without names or email addresses.

**Does Ondatrace send my content to an AI provider?** No. The hosted service runs connector-only: the
reasoning happens in your own Claude, under your Claude plan and Anthropic's terms.

**Can Ondatrace staff see my team's content?** The operator dashboard shows account, membership and
usage summaries, with no routine access to projects or saved content. Staff access data only when
needed to operate or secure the service, investigate a problem or answer a support request, as the
privacy notice describes.

**How long is data kept?** While your subscription is active. After it ends, the Owner can request an
export for 30 days, then the data is deleted; backups are deleted after 35 days. Updates saved by your
Claude are removed after 30 days. The privacy notice lists every retention period.

**Is the hosted service the same code as this repository?** Yes, this repository is published from the
hosted service's code. It may trail the hosted service slightly, and it leaves out things that aren't
part of the agents, such as the template store.

**Where is the data stored, and can you fill in our security questionnaire?** Email
[ondatrace@ondatrace.com](mailto:ondatrace@ondatrace.com).

## Developing locally

The Python package and some commands still use the original internal name `pmo_agents`.

The quickstart below is for working on the code itself, with demo data and tests.

Under the hood, the project organizes fragmented work into evidence-backed project and program intelligence. It connects or ingests messy execution signals, reconstructs likely work, detects cross-project consequences and conflicting claims, and surfaces the few items that deserve management attention.

### Quickstart

```bash
# 1. Start local Postgres
docker compose up -d

# 2. Create venv and install
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"

# 3. Configure environment
copy .env.example .env
# edit .env and set ANTHROPIC_API_KEY if you want live-model runs

# 4. Apply schema migrations (creates pmo_agents + pmo_agents_test databases)
python db/apply_migrations.py

# 5. Seed default config (entitlements for a dev org, intake question tree)
python scripts/seed_defaults.py

# 6. Run tests (offline only, no API key needed)
pytest

# 7. Run tests including live-model checks (needs ANTHROPIC_API_KEY)
pytest -m live

# 8. Hand-drive an intake conversation
python -m pmo_agents.intake.cli --org-id <org-id-from-seed_defaults-output>

# 9. Run the Comms review web app
uvicorn webapp.main:app --reload --port 8000
# then browse to http://localhost:8000/orgs

# 10. Run the calibration pipeline against the bundled fake/demo source
python -m calibration_pipeline.cli run-all --source fake_source --target-size 20

# 11. Create a web app user and log in
python -m webapp.cli create-user --email you@example.com --password yourpassword --org-id <org-id>
uvicorn webapp.main:app --reload --port 8000
# then browse to http://localhost:8000/login

# 12. OR: seed a full demo environment (one org, multiple realistic projects, and data across
# nearly every feature -- backlog, schedule, resources, budget, metrics, comms drafts, risks/
# issues, task-update suggestions, milestone change requests, notifications, a closed project's
# retrospective, and a portfolio rollup with real cross-project findings) and log in as a demo user
python scripts/seed_demo.py
uvicorn webapp.main:app --reload --port 8000
# then browse to http://localhost:8000/login and sign in with the credentials seed_demo.py prints
# (demo@ondatrace.local / demo12345) -- safe to re-run any time to reset the demo data
```

## Web UI

`webapp/` is the server-rendered Ondatrace product (FastAPI + Jinja2).

### Access

Ondatrace-hosted access is arranged directly with the founder. Email [ondatrace@ondatrace.com](mailto:ondatrace@ondatrace.com?subject=Hosted%20Delivery%20Agents) to discuss hosting and setup. Once your workspace is provisioned, you'll receive sign-in and connector instructions.

On a self-hosted install, sign-up is off by default. Set `SIGNUP_ENABLED=true` (with SMTP configured
for the verification email) to let people create their own teams at `/signup`, or create an
organization and its first user from the command line:

```bash
python -m webapp.cli provision-pilot --name "Your Team" --email lead@example.com
```

The command creates the organization with full access and no billing, leaves background automation
OFF, and generates a temporary password when one is not supplied. (Its name is historical.)

Operator accounts (the site-wide `is_operator` flag) can't open a team's workspace or connect an
assistant to it, even as a member; they only reach the admin dashboard and support cases (see
AGENTS.md). Use a separate, everyday account for your own team work.

Users log in at `/login`. A user in exactly one organization lands directly on that org's Today
page. Password reset email works only when SMTP is configured; if it is unavailable, the UI says so
plainly and the operator can issue a new temporary password with:

```bash
python -m webapp.cli reset-user-password --email lead@example.com
```

Every real user is scoped to explicit organizations through `user_orgs`. The first user in a new
organization becomes its Owner; additional users are Members unless changed through the org
membership controls.

### Terms of service

Before entering an organization, users accept the current terms of service (`webapp/terms.py`).
Bumping `TERMS_VERSION` requires re-acceptance. If you self-host, replace these terms with your own.

### Today

`/orgs/{org_id}/today` is the primary product surface.

It combines two complementary jobs:

1. **Organize messy work.** Ondatrace groups source signals into candidate initiatives, preserves
   alternate names, infers only supported sponsor/date/summary fields, compares candidates with
   existing projects, and asks a human to confirm or correct ambiguous boundaries. Choosing
   **Build draft from evidence** creates a reviewable draft with its source evidence carried
   forward; the user does not have to re-enter the project through Intake.
2. **Focus management attention.** The Attention Queue surfaces cross-project impacts,
   contradictions, proposed changes, decisions, and decision-outcome checks. Setup, source sync,
   notifications, and lower-value activity are secondary/collapsed.

Proposed state changes can be accepted/rejected/deferred directly from the relevant Attention item.
Accepting a proposal records human judgment; actual mutations still go through typed,
policy-checked execution paths.

### Projects

`/orgs/{org_id}/projects` lists the projects Ondatrace currently understands. The page emphasizes
project health and last analysis rather than acting as a replacement task-management system.

A discovery-created draft project first shows:

- what Ondatrace inferred,
- which fields remain uncertain,
- the source evidence used,
- and a lightweight **Looks right — start monitoring** review.

The project detail page focuses on status, evidence, risks/issues, sources, commitments, and
relationships to other projects. Backlog, schedule, resource, and metric views remain available
under **Work details** when Ondatrace is acting as a local system of record, but teams using Jira,
Smartsheet, Monday, or another connected system should keep detailed execution work there.

### Cross-project intelligence

Users can define explicit project relationships (dependency, sequence, shared resource, shared
commitment, or other). Portfolio intelligence propagates open source-project risks/issues across
those relationships and creates findings that cannot be produced by analyzing each project in
isolation.

Conflicting proposed facts are recorded as contradictions instead of being silently resolved by
recency. Decisions are first-class historical records and can track an expected outcome plus later
evidence showing whether the intervention improved, succeeded, produced mixed results, or failed.

### Sources and connectors

The **Sources** link on the main navigation opens the source/setup section on Today. Depending on
deployment credentials, users can connect supported Slack, calendar, email, and document providers
or paste/manual-import signals. Source identity, timestamps, reliability, and provenance are
preserved for reasoning and review.

OAuth/connector credentials are encrypted at rest with `ENCRYPTION_KEY`. Organization isolation,
credential scope, approval requirements, and execution policy are enforced by application code, not
by model prompts.

### Automation

Background automation is OFF for newly provisioned organizations until an operator or Owner explicitly
enables it. The worker handles connector sync, signal scans, project cycles, portfolio intelligence,
digests, scheduled follow-ups, maintenance, and failure recording. LLM calls are capped per
organization and material-change gated where practical.

### Help

`/help` is the in-app Ondatrace usage assistant. It answers only from this README's **Web UI** section,
so this section is the product-help source of truth. It should explain how to use Ondatrace, not provide
project-management advice or invent features that are not documented here.

### Demo and deployment checks

For the focused seeded demo:

```bash
python scripts/seed_demo.py
uvicorn webapp.main:app --reload --port 8000
```

For a hosted deployment, run `python scripts/railway_predeploy.py` as the pre-deploy step (it
applies database migrations). Before inviting people, also run:

```bash
python scripts/pilot_preflight.py
python scripts/pilot_smoke.py https://<your-domain>
```

and resolve every blocking failure.

## MCP server

Coaching and industry watch are available on request through the MCP prompts `coach_my_delivery` and `research_industry_watch`. The assistant uses its own model and web search. Coaching is private to the conversation; research findings may be saved as project suggestions only with approval. No server AI is required.

**Want Ondatrace to host the MCP server for your team?** Email [ondatrace@ondatrace.com](mailto:ondatrace@ondatrace.com?subject=Hosted%20Delivery%20Agents) to discuss your team, hosting fees and assisted setup. Hosted access is provisioned by arrangement, not through public self-service signup. You will receive your workspace access and MCP connector address after setup.

**Prefer to run it yourself?** The open-source MCP server can be [self-hosted](#self-hosting) without contacting Ondatrace. The shared-folder skill above is another option that does not require a dedicated server.

`python -m pmo_agents.mcp_server --org-id <org uuid> --user-email <member email>` runs Ondatrace as an
MCP server over stdio, so an AI assistant can ask about one organization's portfolio and add to it.
It answers as that member: anything built on a source they can't read (another person's connected
email or calendar) is left out, and a member limited to some projects sees and proposes only for
those, the same as on their Today page.

- Reading: `what_needs_attention`, `get_attention_item`, `list_projects`, `get_project_status`.
- Suggesting and recording: `add_signal` (an update or meeting note as evidence), `rate_item` (useful
  or not, plus "something's wrong"), `propose_change` (a task's status, owner or dates, or a project's
  target date, landing on Today as a proposed change), `schedule_review`.

Nothing the assistant can call approves, rejects or closes anything, or writes to an outside tool:
those stay in the web app behind review and action policy, so text inside a source email can't talk
an assistant into a decision. Writes are capped at 30 an hour per server process.

**Over HTTPS, with each person's own sign-in (self-hosted or provisioned hosted workspace).** The web app also serves the same tools at
`<APP_BASE_URL>/mcp`. In an assistant that supports remote MCP connectors (for example Claude:
Settings → Connectors → Add custom connector), paste that address. The assistant sends the person to
Ondatrace, where they sign in as usual (with two-step sign-in if they use it), pick the organization,
and choose whether it may only read or also suggest. They can see and disconnect assistants under
Connected assistants. Tokens are stored hashed, last an hour and renew for up to 30 days; removing
someone from an organization stops their assistant at once. Needs `APP_BASE_URL` on the web service;
the sign-in code is in `pmo_agents/mcp_auth.py` and `webapp/mcp_http.py`.

**Locally, over stdio**, the command above answers as the one member you name. It uses `DATABASE_URL`
directly, so whoever runs it already has full database access: use it for your own work, not as a way
to give other people access.

Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "ondatrace": {
      "command": "C:/path/to/pmo-agents/.venv/Scripts/python.exe",
      "args": ["-m", "pmo_agents.mcp_server", "--org-id", "<org uuid>", "--user-email", "you@example.com"],
      "cwd": "C:/path/to/pmo-agents"
    }
  }
}
```

## Calibration pipeline

`calibration_pipeline/` (doc 08) is a standalone offline tool — not an agent, not wired into any
agent's runtime path, never touches Postgres — that turns public issue-tracker datasets into
license-checked, de-identified calibration fixtures + a human-reviewed report used to inform (not
silently set) Risk/Status Agent rubric thresholds. Pipeline stages: fetch → license gate →
normalize → redact → sample → report.

**Two real datasets have been ingested**, both reviewed and approved 2026-09-01 (see
`calibration_pipeline/SOURCES.md`'s review records):
- `jira_antony_jr` (`antony-jr/jira-dataset` on GitHub, Apache-2.0) — ~700K real issues
  reservoir-sampled to 50,000, normalized/redacted/sampled to a 150-issue versioned fixture. That
  specific release asset turned out to have no reopen-history, comments, or issue-links data, so
  only resolved%/cycle-time/label-frequency stats are real for it — the generated report flags
  this prominently rather than let the other fields' zeros be misread as findings.
- `hf_pm_llm_dataset` (HF `ai-in-projectmanagement/ProjectManagementLLM_dataset`, MIT) — a tiny
  (12-row) synthetic EVM cost/schedule-variance dataset, fetched and sampled in full. It's a
  genuinely different shape than an issue tracker (no created/resolved/reopen/comments/links
  concept at all), so its calibration report is almost entirely "data limitations" — low priority,
  ingested mainly to prove the pipeline handles a second, structurally different real source.

Every other source in `calibration_pipeline/SOURCES.md` is still deferred, each needing (1)
explicit user authorization to download it and (2) a human confirming its license terms before a
real fetcher gets implemented and registered.

**Weekly source discovery (automated, informational only)**: `discovery.py` + `candidates.py`
query a few official, structured APIs (GitHub Search API, HuggingFace Hub API, Zenodo REST API —
never freeform web scraping) for datasets whose own metadata mentions waterfall/agile/hybrid PM
keywords, logging anything found into `calibration_pipeline/discovered_candidates.json` (gitignored)
for a human to review later. **This never auto-ingests** — it never writes to `SOURCE_REGISTRY`
and never fetches a candidate's actual data content; that stays gated behind the same
human-license-review process described above. Run it manually:
```bash
python -m calibration_pipeline.cli discover-sources --max-results 5
```
or wire it up to run weekly via the OS's own scheduler (no in-process scheduler/new dependency —
consistent with this pipeline's "standalone, manually-invoked offline tool" positioning):
```bash
# Windows Task Scheduler
schtasks /create /tn "pmo-agents-source-discovery" /tr "C:\path\to\.venv\Scripts\python.exe -m calibration_pipeline.cli discover-sources" /sc weekly /d MON /st 09:00

# cron (Linux/Mac)
0 9 * * 1 /path/to/.venv/bin/python -m calibration_pipeline.cli discover-sources
```

## Digests and notifications

`src/pmo_agents/digest/` generates a point-in-time daily/weekly/monthly progress digest for an
org (status/risk/issue/task-update changes since the last digest of the same period type),
plus milestone-stress/success alerts written by Orchestrator and the schedule page respectively.
All land in one shared `/orgs/{org_id}/notifications` inbox. Same "plain CLI subcommand, no
in-process scheduler" precedent as the calibration pipeline's discovery job above — run manually:
```bash
python -m pmo_agents.digest.cli generate --org-id <uuid> --period daily
```
The background worker (below) generates all three on its own, per org: daily at 08:00, weekly on
Monday at 08:00 and monthly on the 1st at 08:00, in the org's timezone, skipping any period in which
nothing changed. It needs no per-org scheduler entries; the CLI above is for a one-off run.

Milestone-stress alerts are created by the daily project cycle (no separate scheduling needed); milestone-success alerts are created synchronously the moment a
milestone is marked completed on the schedule page (no scheduling needed at all).

## Maintenance scripts

`webapp/rate_limit.py`'s login/signup rate limiting is backed by a real `rate_limit_attempts`
table, not in-process memory, so it stays correct once this app scales to more than one instance.
Old rows are simply never counted again once outside a bucket's own window (harmless dead weight,
not a correctness risk), but `scripts/cleanup_rate_limit_attempts.py` deletes them periodically —
same "no in-process scheduler, CLI-driven" precedent as the jobs above:
```bash
python -m scripts.cleanup_rate_limit_attempts
```
```bash
# Windows Task Scheduler
schtasks /create /tn "pmo-agents-cleanup-rate-limits" /tr "C:\path\to\.venv\Scripts\python.exe -m scripts.cleanup_rate_limit_attempts" /sc daily /st 03:00

# cron (Linux/Mac)
0 3 * * *   /path/to/.venv/bin/python -m scripts.cleanup_rate_limit_attempts
```
A missed run is a performance concern (the table grows a little larger), never a security one.
If you run the background worker (below) you do not need this scheduler entry: the worker runs
this cleanup, the legacy-billing grace enforcement, and `job_runs` pruning daily on its own.

## Background worker

`src/pmo_agents/worker/` runs the app's recurring work on its own, for every org, instead of one
hand-wired scheduler entry per org. Each tick finds the jobs that are due, claims each with a
Postgres advisory lock (so two overlapping ticks or two instances never run the same thing),
runs it in its own transaction, and records the outcome in `job_runs`. Phase A runs the free and
cheap jobs: connector syncs (every 15 min), calendar and email pulls into the project-signal
inbox (30 min), the project signal scan (only when there are new messages), and the maintenance
jobs (rate-limit cleanup, legacy-billing grace enforcement, `job_runs` pruning). Jobs only run
for orgs with an enabled entitlement, and signal-feeding jobs need `project_signals`. The
daily project cycle (Phase B2) runs at 08:00 in each org's timezone for every finalized project of an
org with automation on: task updates, status, risks, the conflict check and comms, exactly as
`scheduled-cycle` does, but change-gated. A project whose deterministic status, findings and evidence
have not changed costs no LLM calls, a fresh status report is still saved at least every few days so
Portfolio does not call it stale, and no comms draft is added while one for the same project and
audience is still unreviewed. The org portfolio rollup runs after the project cycles, the same way: it is skipped when nothing
changed (and saved at least weekly), and the portfolio comms draft follows only a rollup that changed.
Digests run daily, weekly and monthly, and a period with nothing in it is skipped, not sent.

**Event-triggered syncs (Phase D, Slack only).** A connector normally waits up to 15 minutes for
its next `connector_sync` poll. A real Slack workspace can instead notify this app the moment a
message posts: in the Slack app's own dashboard, under Event Subscriptions, set the Request URL to
`https://<your-domain>/webhooks/slack/events` and subscribe to the `message.channels` bot event
(add `message.groups` too if you use private channels). Set `SLACK_SIGNING_SECRET` (from the same
dashboard's Basic Information page) on the web service -- without it every inbound event is
rejected, never silently trusted. A real event then marks that connector due, and the worker's own
`connector_sync_triggered` job (polling every 30s) picks it up well inside a minute. This is purely
additive: with no Events subscription configured, connectors still sync every 15 minutes exactly as
before.

**Per-org controls (Phase B1).** Schedules like "daily at 08:00" run in the org's own timezone, and
the worker only runs anything for orgs that have automation switched on. Migration 052 switches
every existing org off, so nothing starts spending money until you opt an org in:

```bash
python -m webapp.cli set-org-timezone --org-id <id> --timezone America/Denver
python -m webapp.cli set-org-automation --org-id <id> --enable
```

An org's Owner can do both from the app itself at `/orgs/{org_id}/automation` (Phase C), which also
shows that org's own recent `job_runs`; an operator sees the same across every org, plus failures
in the last 24h, at `/admin/jobs`.

Each org also has a rolling 24-hour cap on LLM calls made by the worker (default 200,
overridable in `agent_config`); a run that would exceed it is recorded as skipped. To see what a
tick would do without running anything, use `--dry-run`.

```bash
python -m pmo_agents.worker --dry-run                 # list what is due; run nothing
python -m pmo_agents.worker --loop                 # long-lived service, ticks every 60s
python -m pmo_agents.worker --once                 # one tick then exit, for a platform cron
python -m pmo_agents.worker --loop --tick-interval 30
```

**Deploying on Railway:** add a second service from this same repo and image and set
`SERVICE_ROLE=worker` on it: the image's start command runs the worker for that value and the web app
otherwise (or set its start command to `python -m pmo_agents.worker --loop` yourself). It needs the same variables as the web service
(`DATABASE_URL`, `ENCRYPTION_KEY`, `ANTHROPIC_API_KEY`, the OAuth client ids and secrets,
`SENTRY_DSN`). The worker does not run migrations; apply the `job_runs` migration
(`051_worker_jobs.sql`) and the Phase B1 migration (`052_worker_phase_b1.sql`) to the production database first. If it is missing the worker logs a
clear error and exits (code 2) instead of failing every job on every tick. Set `WORKER_ENABLED=false` on the worker
service to pause it (it keeps ticking and heartbeating but runs no jobs).

Every tick sends a Sentry Crons check-in (`worker-tick`), so Sentry alerts if the worker stops
ticking or a tick hangs; job failures are reported individually, tagged with the job and org.

## Scope

**What exists.** The product centers on Today, source-first workspace discovery,
cross-project findings, contradictions, proposed-change review, project health, decisions/outcomes,
and bounded automation. Detailed backlog/schedule/resource views remain available when useful but
are not the product's primary story.

Integrations currently include supported Slack, Google/Microsoft calendar, email, docs, and the
connector registry/MCP adapter. Operations include background jobs, LLM-call caps, credential
encryption, Sentry integration, failure recording, and a pre-deployment check.

**Known gaps:**
- Jira and several enterprise meeting/work-management adapters still need production credentials
  and full adapter hardening.
- No SSO.
- OAuth app verification/consent-screen requirements must be completed before broad external use.
- Most calibration sources need explicit download authorization and license review
  (`calibration_pipeline/SOURCES.md`).

## Contributing

**Tried Delivery Agents?** [Share 30 seconds of feedback](https://docs.google.com/forms/d/e/1FAIpQLSe2jncNAePKjP6USTHAMXmOw1npc4FqrVHAzDYzJNMLroRSrg/viewform?usp=pp_url&entry.729082094=Ondatrace+Delivery+Agents). Tell me what you tried and where it helped or got stuck. No sign-in. Email optional.

[Report a problem or suggest a change](https://github.com/jsconu/ondatrace-delivery-agents/issues/new). Include what you expected, what happened and a small fictional example someone else can reproduce. For a security concern, use the [private reporting instructions](SECURITY.md).

Use only synthetic data in feedback, issues, pull requests, tests and benchmarks. Leave out customer records, private messages, credentials and production logs. Read [the privacy rules](AGENTS.md) before changing the code.

## Contributors

Maintained by [Justin Scoville](https://github.com/jsconu). Thank you to everyone who tests a workflow, documents a setup step or contributes a fix. [See code and documentation contributors](https://github.com/jsconu/ondatrace-delivery-agents/graphs/contributors).

## License

Copyright (C) 2026 Ondatrace LLC.

This program is free software: you can redistribute it and/or modify it under the terms of the GNU Affero General Public License as published by the Free Software Foundation, version 3. It is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See [LICENSE](LICENSE) for details.
