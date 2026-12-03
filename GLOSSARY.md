# pmo-agents / Ondatrace

An AI-native program intelligence product for interpreting project signals across systems, maintaining state over time, surfacing evidence-backed risks/dependencies/decisions, and taking bounded actions under explicit human oversight.

Internally the implementation uses multiple specialist agents, but **“multi-agent PMO” is not the product positioning**. Agents are an implementation technique. The product story is signal ingestion → evidence-backed judgment → management attention → bounded action.

## Product principles

- Preserve source evidence and provenance.
- Keep deterministic rules separate from model inference where practical.
- Treat organization authorization and action policy as application boundaries, never prompt instructions.
- Maintain longitudinal state; absence of a finding is not proof of resolution.
- Prefer management decisions/actions over generic summaries.
- Gate recurring LLM work on material change to reduce cost and noise.
- Graduate autonomy according to consequence; committed milestones and external/customer-facing actions require stronger human review.
- Avoid PMO jargon in the user experience.

## Language

**Org Membership**:
A user's relationship to one specific org: whether they're its Owner or a plain Member, plus their
own effective access to the Portfolio and Projects areas (an Owner always has full access; a
Member's area access can be individually restricted).
_Avoid_: role, permissions, access level.

**Billing Gate**:
The check that blocks an org from using its own pages until it has real billing in place (a paying
Stripe customer, a pilot exemption, or an active legacy grace period). Does not apply to the
billing setup pages themselves, so a blocked org always has a way to fix it.
_Avoid_: paywall, billing check.

**Header Skyline**:
The small per-project building visualization shown in the header of every org-scoped page, one
building per finalized project, colored by that project's own latest Status Agent classification.
It represents real project health only; the archived points/levels UI is not part of the active
product.
_Avoid_: header build, project tower.


**Evidence**:
Source material or directly observed system state. Evidence may be reliable without being an
approved commitment or verified project fact.
_Avoid_: truth (when referring to an ununverified external message).

**Inference**:
A deterministic or model-derived interpretation supported by Evidence. An inference must remain
distinguishable from Verified State.
_Avoid_: verified finding, fact (unless separately confirmed).

**Proposal**:
A bounded candidate change or action that has not yet become authoritative state. Authorization
policy determines whether it executes automatically or waits for human review.
_Avoid_: update/change (when it has not actually executed yet).

**Verified State**:
Verified project state established by an an authoritative source or an approved/executed action.
External messages do not become Verified State merely because an agent interpreted them.

**Action Policy**:
Deterministic application logic that decides whether an agent-proposed action may auto-execute,
requires human review, or is forbidden. Model confidence never grants authority.
_Avoid_: agent permission (authorization does not live in the model).

**Personal Source**:
A message pulled from one person's connected email or calendar. Only that person (its owner) may
read it -- not other members, not org owners. Recorded when the message is written
(inbox_messages.is_personal / owner_user_id); a personal message whose owner is gone is readable by
no one.
_Avoid_: private message, restricted source.

**Evidence Audience**:
Who may see something derived from sources (a suggestion, finding, decision, claim): everyone in
the org, or the members who may read every source it rests on. Decided in one place,
source_access.audiences, for a whole batch of items; anything it cites but can't check (a missing
source, an edited version, copied text with no source) makes it visible to no one.
_Avoid_: readers list, visibility, permissions.

**Sign-in State**:
The one-time token that ties a provider sign-in (Slack, Jira, Google, Microsoft, Zoom, ...) back to
the person who started it and the organization they started it in. Issued and checked only by
webapp/oauth_state.py: it works once, for ten minutes, for that person, while they still belong to
that organization.
_Avoid_: OAuth state row, nonce.

**Sync Checkpoint**:
Where an unfinished sync left off between batches (email, connector signals, meeting transcripts),
sealed to the organization, connection, person and account it was made for, so it never reads
back anywhere else. pmo_agents/paging_checkpoint.py.
_Avoid_: cursor, paging state, nextLink.

**Evidence Chain**:
What an attention item rests on, followed back to its source messages: a proposal's evidence, a
decision's evidence and outcome evidence, or both sides of a contradiction. The visibility rule and
the item's detail page read the same chain (portfolio_intelligence/evidence_chain.py).

**Attention View**:
The attention queue and its items as one member sees them. An item is shown only if the member can
read every Personal Source in its Evidence Chain and it is within their Today scope (a project
manager without Portfolio access sees only their own projects); otherwise it is hidden entirely,
not summarized. Every read (Today, the item page, its actions, the menu count, the Projects and
Portfolio counts, the MCP server, alert recipients) goes through it and must name the member who is
looking.
_Avoid_: filtered queue, permissions check.

**Work Role**:
What someone does in an organization: a leader (oversees several projects; only leaders receive takeaways from
others' own email and meetings, and only an Owner designates them), a project manager, or (offered only to an Owner
or Admin) someone who only manages the account. It is never a permission: Owner and Admin come from registering the
organization or an Owner's promotion, and answering never grants them (pmo_agents/pilot_setup.py).
_Avoid_: role (alone), account admin.

**Open Invitation**:
An invitation to join an organization that nobody has accepted and whose link still works (pmo_agents/invitations.py).
Only open invitations take a seat or can be accepted; recently expired ones are listed so an admin can send again.
_Avoid_: pending invite (ambiguous about expiry).

**Source Currency**:
Whether a connected source is being read now. Two questions, answered in source_freshness.py for every caller: does a
person need to fix it (Today's line), and may evidence from it be out of date (what assistants and findings say, which
also counts never-checked and switched-off sources).
_Avoid_: source health (the assistant tool's name for the report, not the rule), sync status.

**Follow-through Reading**:
The headline, reason and next step a decision follow-through observation gets, worded in one place
(portfolio_intelligence/follow_through_reading.py) from facts the observation records: a tool's reading of the task,
a source-backed project date, a connected plan, a customer commitment, or a dependent task. A reading from a source
that is not current draws no conclusion.
_Avoid_: guidance (that's Guidance), explanation text.

**Guidance**:
What Ondatrace adds to a suggestion beyond the suggestion itself: its people side (change
management, training, enablement), the viewer's own coaching tip, and outside factors from the
Brief. Shown folded under the suggestion; private where it's coaching (pmo_agents/guidance.py).
_Avoid_: tips, extras, annotations.

**Brief**:
What Industry watch shows an organization right now: outside changes (regulation, vendors, security,
market, competitors, customers) that affect its projects, weighted by the org's section settings.
Items explain how an outside change bears on a project; the actions stay with the project's own
suggestions (pmo_agents/industry_watch/brief.py).
_Avoid_: news feed, alerts.

**Agent Memory**:
A short standalone lesson, preference or fact that agents recall into later runs (e.g. a lesson
from a closed project's retrospective). Anything a model produced starts as a Proposal and only
reaches a prompt once an Owner approves it; recalled memories are background context, never
instructions. Holds only what has no other home, never a copy of project data.
_Avoid_: knowledge base, notes.

**Plan**:
What an organization may see and do: the free plan (one person, one project, their own Claude reads their tools and
reviews the project) or a plan with team features. Callers ask `plan_for(conn, org_id)` and then `plan.allows(capability)`,
`plan.page_open(path)`, `plan.may_call(tool)` or `plan.is_free`; nobody else reads `org_account_plans`, tests a plan's
name or keeps a list of hidden pages or allowed tools (pmo_agents/plan.py). Not the billing gate (what an organization
must pay or activate next) and not a deployment switch (`pilot_scope`).
_Avoid_: tier, Lite (alone; "free plan" is what people see), is_lite.

**Capability**:
A named group of pages and actions a plan can allow or withhold (members, portfolio, automation, sending...). Templates
and routes ask for a capability, never for a plan name or a URL.
_Avoid_: feature flag, permission (that's a member's access within an organization).
