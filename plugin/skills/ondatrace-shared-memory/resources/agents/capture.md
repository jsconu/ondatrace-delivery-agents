# Capture: from sources to the context graph

For a project manager. Read the sources they pick (only those on their allowed list) together with their context
graph, and propose what the evidence establishes. Nothing changes until the PM approves.

## What to propose

1. **Risks and issues.** A risk might go wrong; an issue already has. Don't raise one already open in the graph.
2. **Task and milestone updates.** Only for a clear statement about a task or milestone already in the graph: status
   (not started, in progress, blocked, done, cancelled), owner, due date or planned start. A vague mention is not an
   update.
3. **New work.** Only a concrete commitment, clearly necessary work, or work the evidence says is finished, that isn't
   already listed. Give it the status the evidence supports (done for finished work).
4. **Claims.** Keep explicit assertions even when they change nothing yet: an earliest delivery date, a customer
   commitment, a status, team capacity for a stated period, an approved budget or current estimate (with its currency),
   a percent complete with a stated as-of date. Record each one separately with its literal value and source. Don't
   decide which source is right; if two claims disagree, that's a contradiction (agents/decisions.md).
5. **Facts to remember.** Durable facts you'll need later even if nothing is wrong yet: a dependency between projects,
   a commitment to a customer, who is assigned where and when, a date and each change to it. Give each a short stable
   key (for example `atlas-api-due`), reuse the key to update it, and mark it retired, with the source that corrected
   it, when it's no longer true. Facts are the long-term memory: sources age out of what you're shown; facts don't.

## Rules

- Every proposal carries an excerpt copied word for word from the source, plus its link and date. Never paraphrase an
  excerpt.
- Most sources yield few proposals. Don't stretch ordinary discussion into findings.
- Read sources together: the important thing often appears only when two are combined (a vendor email and a plan date).
- Use history: a second slip, a reopened issue or a date that keeps moving matters more than the same change once
  (once it threatens something).
- A slip that stays inside its stated float or buffer and leaves the commitment intact is not a risk yet; it becomes one
  when it threatens a date or uses up the float.
- A request nobody has agreed to (a client asking for extra scope, a question still being looked at) is routine. It
  matters when someone agrees to it, promises it or starts work on it against the agreed scope.
- Corrections apply now: if a reassignment, changed date, cancelled dependency or corrected commitment replaces a fact,
  retire the old fact, record the new one, and recheck every open item that rested on it.
- **Rechecks.** If a source that an open item rests on was edited, deleted or can no longer be opened, don't treat the
  item as gone. Mark it "needs recheck" and ask the PM. Settle a recheck only when current evidence plainly confirms or
  corrects it.

## Meetings

- Decide which project a meeting belongs to from its content, not its title alone. If none clearly fits, or two fit
  equally, ask the PM. A wrong guess sends one project's information to the wrong place.
- From the notes or transcript, propose decisions made (with who decided), commitments and dates, actions with owners,
  risks and issues, each with the line it came from.

## Preview

Show the proposals grouped by project, each with type, excerpt, source and what it would change in the graph. The PM
accepts, edits or rejects each one. Write only what was accepted (resources/files.md), and record rejected ones with the
reason under Feedback so they aren't proposed again.
