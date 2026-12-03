# ADR-0005: Source-first workspace reconstruction

## Status

Accepted — 2026-09-25

## Principle

**Ondatrace adapts to the work. The work should not have to adapt to Ondatrace.**

Organizations rarely present a clean project model. Names differ across systems, dates conflict,
dependencies live in meetings, ownership is implied, and some substantial initiatives are underway
before anyone creates a formal project object.

Ondatrace should therefore begin with evidence from the systems where work already happens and
reconstruct a useful working model from that evidence.

## Decision

The preferred first-run flow is:

1. connect or paste source signals;
2. classify substantial coordinated work;
3. group related signals into candidate initiatives;
4. preserve alternate names and source provenance;
5. compare candidates with existing projects;
6. surface ambiguous project boundaries rather than forcing them;
7. infer only fields supported by evidence;
8. let a human confirm/correct the structure;
9. create a reviewable draft with the evidence carried forward;
10. start monitoring without requiring a complete charter.

A human should not need to retype information Ondatrace already observed.

## Human role

Human attention is most valuable for:

- confirming identity and boundaries;
- correcting wrong inferences;
- resolving contradictory sources;
- making consequential decisions;
- authorizing actions.

Humans should not become Ondatrace's synchronization or data-entry layer.

## Product test

Before adding any required project field, setup screen, or maintenance workflow, ask:

> Can Ondatrace derive a useful hypothesis from existing evidence first?

If yes, present the hypothesis with provenance and uncertainty and ask for correction only when
needed.

## Safety boundary

Reconstruction does not mean silent truth creation.

Observed source content remains evidence. Inferred sponsor/date/project identity remains explicitly
marked as inferred until a human or authoritative source verifies it. Project merges are never
silent. Ambiguous identities remain reviewable questions.

## Consequences

This moves Ondatrace away from being another application users must maintain and toward an organizing
layer over fragmented work.

The discovery model should expand over time to infer project relationships, shared commitments,
work actors, and portfolio structure while preserving the same evidence-first review pattern.
