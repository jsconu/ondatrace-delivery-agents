# ADR-0004: State-change review and program intelligence

## Status

Accepted — 2026-09-25

## Context

Ondatrace needs a strong boundary between noisy execution signals and the smaller set of facts that
should drive project and portfolio reasoning.

Emails, chat messages, meeting notes, task updates, and connector events can contain useful evidence
without being authoritative. A single signal may imply several different changes: a date may be at
risk, a dependency may have shifted, scope may be changing, or a management decision may be needed.

Treating the whole source message as one project update would make review coarse, hide assumptions,
and allow one weak inference to contaminate unrelated project state.

## Decision

### Proposed changes are narrow and independently reviewable

External evidence can create `state_change_proposals`. Each proposal targets one field or
relationship and carries rationale, assumptions, evidence references, confidence, and optional
time/budget/scope impacts.

A proposal is not verified state. Each proposal can be accepted, rejected, or deferred separately.

### Decisions are first-class and historical

`decision_records` preserve the decision, actor, rationale, evidence, linked proposed changes, and
expected time/budget/scope effects. A later decision supersedes an earlier one; history is not
rewritten.

### Signal quality is explicit

Normalized inbox evidence carries source reliability, freshness information, actor role/authority,
and whether it is direct observation. Deterministic helpers compute freshness and effective
confidence.

These values inform reasoning; they never silently convert weak evidence into verified state.

### Risk lifecycle requires resolution evidence

Risk detector silence changes an active risk to `needs_confirmation`, not resolved. Resolution
requires explicit evidence and a named resolver. This prevents a risk from disappearing simply
because one later scan did not detect it.

### Follow-ups are bounded records

A finding that depends on future evidence can create a `follow_up_reviews` record with a time,
source-change, or manual trigger. The LLM does not receive arbitrary scheduler authority.

### Quality metrics focus on useful control

The schema exposes early measurements of whether proposed changes are reviewed and grounded:

- open proposed-change count
- critical open-change count
- average proposal review time
- evidence coverage on accepted changes

Additional metrics should be added only when Ondatrace has enough outcome history to measure them
honestly.

## Product stance

Ondatrace does not require an organization to adopt a named project-management method or ritual.

The product should preserve useful project state across existing tools with the lowest reasonable
ceremony. Human review is strongest where a proposal changes commitments, scope, dates, authority,
or external communication; low-consequence evidence capture can remain automatic.

Cross-project and portfolio reasoning remain core goals. The same verified-state model should make
it possible to identify when one project's change creates risk or a decision elsewhere.

## Consequences

The system now has the primitives required for a stronger Today experience:

signal -> finding -> proposed change -> verified state -> decision/options -> bounded action ->
future review.

The UX should make that chain understandable without exposing internal architecture vocabulary
unless it helps the user make a decision.
