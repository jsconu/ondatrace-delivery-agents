# Risk: checks to run on every review

For a project manager's projects, using the context graph. Run these checks, then propose only new risks and issues
(not ones already open, and not ones the PM rejected before for the same reason). Each one follows
agents/contract.md: what it threatens, status, severity with a reason, evidence, a suggested next step with the people
side.

1. **Dependency chains.** An overdue task or milestone that others depend on. Report the root (the overdue item whose
   own predecessor isn't overdue) and everything downstream it pushes, not each link separately.
2. **Float running out.** A predecessor's latest expected date is now so close to the dependent item's start that
   there's little or no slack left, even though nothing is late yet. Report it when the slack is used up or about to be,
   not while it's comfortably inside the buffer.
3. **Blocked without an owner.** A blocked item with nobody named to unblock it, or blocked for more than 5 days.
4. **Technical debt language.** Repeated mentions of workarounds, "temporary fix", "hack", "we'll clean it up later",
   "tech debt" on the same work.
5. **Scope creep.** Work being added or started that isn't in the agreed scope, once someone has agreed to it or started
   it. A request nobody agreed to is routine.
6. **Reopened work.** Something marked done that's been reopened, especially more than once.
7. **Close to a launch.** Within 14 days of a key milestone, raise the severity of risks that touch it by one level.
8. **Customers would notice.** If the evidence shows customers or external parties would feel it (a customer
   commitment, a public date, a support change), say so and raise the severity by one level.
9. **Repeated slips.** A date that has moved twice or more. Several small slips that together still fit inside the
   stated float aren't a risk until the float is used up.

Don't report: things going fine, completed work, an issue the evidence shows is already handled, a tight but feasible
plan nothing threatens yet, or something that would only go wrong if something else went wrong first ("exposed").
