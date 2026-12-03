# ADR-0005: Source-first workspace discovery

## Status

Accepted — 2026-09-25

## Principle

**Ondatrace adapts to the work. The work should not have to adapt to Ondatrace first.**

Organizations are messy. The same initiative may have different names in Jira, email, chat, meeting
notes, spreadsheets, and executive conversations. Dates conflict. Ownership is implied rather than
declared. Dependencies are discussed before they are formally modeled. Some work is already
underway before anyone creates a clean project record.

Requiring users to model that world inside Ondatrace before Ondatrace can reason about it would reproduce
the setup burden the product is meant to reduce.

## Decision

### Signals may exist before projects

Org-level evidence is valid input even when Ondatrace cannot yet assign it to a project.

Source connectors and manual signal capture therefore feed an organization-level evidence pool
before project boundaries are known.

### Ondatrace proposes structure

The workspace-discovery layer can group substantial work signals into discovered-work candidates.

A candidate may contain:

- a working name
- alternate names observed across sources
- source evidence
- structural confidence
- carefully bounded inferred details
- a possible match to an existing project
- an explicit ambiguity when the boundary is uncertain

A candidate is a hypothesis, not verified project state.

### Ondatrace never silently creates or merges projects

Name similarity and source evidence may suggest that two labels refer to the same work. They do not
grant authority to merge organizational records.

High-confidence matches are proposed. Medium-confidence matches become questions.

### Human effort should add judgment, not data entry

The preferred human actions are:

- **confirm** — yes, this is real work;
- **correct** — these labels do or do not refer to the same thing;
- **decide** — choose between conflicting commitments or boundaries;
- **authorize** — approve a consequential action.

Ondatrace should avoid asking a human to retype an owner, date, source, dependency, or project summary
that can be retrieved or responsibly inferred from existing evidence.

### Intake becomes gap-filling, not the mandatory front door

When discovered work is confirmed as a new project, Ondatrace creates a draft using the evidence it has
already collected and starts Intake with that context.

The conversation should ask only for material missing information, ambiguity, or corrections.

### Inference stays conservative

An email sender is not automatically a sponsor.

A date mentioned in a message is not automatically a target date.

A similarly named initiative is not automatically the same project.

Inference is strongest when source semantics or multiple independent signals support the claim.

## Product test

For every setup field or configuration step, ask:

> Could Ondatrace retrieve or infer this before asking the user?

If yes, the default design should be to do that first.

## Consequences

The first-use loop becomes:

source systems -> raw evidence -> substantial-work signals -> discovered work -> human
confirmation/correction -> project/program structure -> ongoing reconciliation.

This allows Ondatrace to become useful in an imperfect organization rather than requiring the
organization to become clean enough for Ondatrace first.

## Note, 2026-10-06: projects imported from a planning tool start active

When a person connects a planning tool (Jira, through `pmo_agents/jira_import.py`) and ticks the
projects to bring in, each new project is created **finalized** rather than as a draft that goes
through Intake. The product owner chose this: the tool already carries the project's name, issues,
owners and dates, so a draft would hold back the daily cycle and Today for no new information.

The rule above still holds in spirit: nothing is created until a person confirms it (the tick and
"Import selected" are the confirmation), and nothing is guessed. The project's name is recorded as
confirmed, its description as inferred, and sponsor and target date as unconfirmed. Those gaps are
raised as "Get set up" nudges on Today (`pmo_agents/setup_nudges.py`) instead of an Intake
conversation. Discovered work from messages, which carries much less structure, still becomes a draft.
