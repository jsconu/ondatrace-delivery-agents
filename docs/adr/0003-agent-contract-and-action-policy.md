# ADR-0003: Agent operating contract and deterministic action policy

## Status

Accepted — 2026-09-25

## Context

Ondatrace's agents already have a strong pattern: deterministic application logic computes important
facts first, while LLMs explain, synthesize, or propose bounded changes. As the number of agents and
connectors grows, repeating safety and authority rules independently in each prompt creates drift.

External content also has several meanings that must not collapse into one another. A message can be
real evidence without being an approved commitment. A model can infer a likely risk without making
that inference verified project state. An agent can propose a change without having authority to
execute it.

Finally, execution rules had started to live in individual agent implementations. For example,
Task Update Agent directly interpreted operating_mode. That works locally but makes graduated
autonomy harder to reason about across task updates, milestones, communications, and future actions.

## Decision

All LLM-backed agents follow one shared operating contract from
`pmo_agents.agent_contract.UNIVERSAL_AGENT_CONTRACT`.

The conceptual lifecycle is:

1. **Observe** — receive source evidence and current project state.
2. **Infer** — derive a finding, classification, or interpretation while preserving uncertainty.
3. **Propose** — express a bounded candidate change, decision, communication, or follow-up.
4. **Authorize** — deterministic application policy decides whether the action may execute,
   requires review, or is forbidden.
5. **Execute** — mutation occurs only through a typed application tool or human action.
6. **Verify** — the tool result, not the model's expectation, determines whether the mutation
   actually happened.
7. **Record** — preserve evidence, rationale, review/execution outcome, and history.

Four information layers remain distinct:

- **Evidence**: source material or directly observed system state.
- **Inference**: a system/model interpretation supported by evidence.
- **Proposal**: a candidate change or action that has not yet become authoritative state.
- **Verified state**: verified project state established by an authoritative system or approved
  human/application action.

Execution policy lives in `pmo_agents.action_policy`. LLM confidence is never an authorization
input.

Initial policy intentionally stays conservative:

- recording evidence may execute automatically;
- bounded native-task updates may auto-execute in autonomous mode;
- customer-facing task updates require review even in autonomous mode;
- coaching-mode task changes require review;
- committed milestone changes require review;
- verified-state changes proposed from external evidence require review;
- internal and external agent-written communications remain review-first;
- risk/issue closure remains review-first at the policy layer and detector disappearance alone is
  not considered resolution evidence.

Existing specialized deterministic safeguards remain in place. This ADR does not move tenant
authorization, entitlements, database constraints, or credential scope into prompt logic.

## Consequences

### Positive

- Every agent receives the same rules for provenance, uncertainty, authority, and mutation claims.
- Product behavior can move toward graduated autonomy without scattering policy conditionals across
  agent packages.
- External connectors can feed evidence aggressively without automatically rewriting commitments.
- Human review requirements become testable application behavior rather than prose.
- Prompt duplication is reduced by composing one shared contract exactly once.

### Costs

- Some existing behaviors are not yet routed through the central policy and must migrate gradually.
- The current database schema does not fully represent Evidence / Inference / Proposal / Verified
  State as first-class generic records.
- Risk auto-closure currently relies on detector disappearance in older code. Replacing that safely
  requires explicit last-observed/resolution-evidence semantics rather than simply leaving every
  historical risk open forever.

## Follow-up

1. Route milestone and communications execution through `action_policy`.
2. Add explicit source-quality/freshness metadata to normalized signals.
3. Introduce state-change proposals for external evidence that would change scope, dates,
   owners, or commitments.
4. Replace detector-disappearance risk closure with explicit resolution evidence + review semantics.
5. Add first-class decision records with supersession rather than destructive editing.
6. Add bounded follow-up scheduling (review_at / review_trigger) for findings that depend on future
   evidence or deadlines.
