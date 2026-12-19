# Project dashboards and portfolio views

A view is built on request in the chat. It's a snapshot: show "As of <date and time>"
at the top and what it was built from. Nothing updates live; build a new view to refresh it.

## Rules for every view

- A PM's dashboard comes only from that PM's context graph. The leader's portfolio view comes only from the portfolio
  graph. Never fill gaps from anywhere else.
- Show confirmed items as fact; label reported and inferred ones; show contradictions as contradictions.
- Each item shows its ID so people can find it in the file.
- End with coverage: files read, anything that couldn't be read, and how recent the newest information is (per PM in
  the portfolio view).
- Keep it calm: the few things that need action first, details folded beneath.
- Save a copy only when asked: the leader's to reports/ as Markdown, a PM's in their own folder.

## Default: project dashboard (for a PM)

1. **Needs you now:** look-again dates that have come, open high and medium risks and issues, contradictions,
   proposals waiting, decisions due for review, each with the next step.
2. **Status:** each project's status by the rules in agents/status.md, with its reason and stale items.
3. **Dates:** commitments with their confirmed dates and the latest reported ones; gaps marked.
4. **Dependencies:** what the project waits on and what waits on it.
5. **Decisions:** recent decisions, expected outcome, review date, follow-through, what the evidence says so far.
6. **Recent:** the last two weeks, newest first, folded.
7. **Shared with the leader:** open shared-up items and any notes from the leader.
8. **Coverage.**

## Default: portfolio view (for the leader)

1. **Needs your decision:** at most five items, one sentence each, with who asked.
2. **Projects at a glance:** one row per project: on track, at risk, off track or unknown; next key date; main reason.
3. **Cross-project risks:** linked items, confirmed or inferred.
4. **Contradictions between PMs.**
5. **Decisions to review.**
6. **Coverage:** PMs who haven't shared since the last merge, and files that couldn't be read.

Takeaways only, as they were shared. Never add detail the PM didn't share.

## Choosing views

During setup (leader: walkthrough A7; PM: walkthrough C4), or whenever someone asks:

1. Show the default as a short list and ask whether to keep it.
2. Ask:
   - What do you use this view for, and when (weekly meeting, monthly review, steering committee)?
   - Which sections, in what order? Anything to add, such as budget notes, a RAID log or one line per workstream?
   - How far back should "recent" go?
   - Which projects (all, or a named group)?
3. Offer extra views only when they serve a real decision, such as a steering-committee page for one program or a
   dependency map.
4. Save the choice (leader: settings.md; PM: the Dashboard section of their context graph), with preview and approval.
5. Build a sample from current or fictional data, and adjust once more if they want.

## Changing things from a view

A view is a read-only snapshot. People change items by telling you in the chat, using the item's ID: "delay A-4 until
Friday", "dismiss PR-2", "A-7 is done", "restore A-3", "show the history for Atlas". Never imply a view is connected to
the files or updates itself. Offer a new view after changes are saved.

- Keep a Dashboard state section in the person's own graph: item ID, disposition (Active, Delayed, Completed,
  Dismissed, Ignored or Removed), until, changed, and a list of events with the reason and the earlier value. Add to
  the events; never rewrite them. Keep the original evidence and records.
- Use one record per underlying item, matched by ID, never by title alone. Never invent a completion or a date.
- Apply saved dispositions in every later view and review. Delayed items come back on their date. Restoring an item
  keeps its evidence and earlier events.
- Delaying or dismissing changes only what's shown. It never hides a risk from the status rules or from something the
  leader has to know. If materially new evidence appears on a dismissed item, raise it for review.
- Don't change a confirmed commitment without confirmation, or close a linked risk just because a task is done.
- For "add a rule", follow resources/agents/learning.md.
- Save under resources/files.md. Never share up silently, edit another person's graph or update other tools.
