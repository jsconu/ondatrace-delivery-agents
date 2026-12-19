# Learning: getting better for each person

The skill improves how it works for each person from their corrections. The skill itself never changes on its own,
and nothing is sent anywhere. This is the same overlay as the PMO Skills collection, with one difference: here each
person has a file of their own, so what they approve is kept between chats.

## When someone corrects you

1. Finish the task with the current rules. Never hold up an answer to ask for feedback.
2. When the person corrects a judgment, disputes an escalation, adds a constraint you missed, or asks for a different
   format: say so, recheck the evidence, and fix the answer. Don't accept a correction the evidence contradicts; show
   the evidence and let them decide.
3. Sort what you learned into one of three kinds:
   - **Case fact:** true for this item only ("the vendor date is May 15"). It goes in the graph as evidence or a
     decision, not as a rule.
   - **Working rule:** a lasting preference or judgment for this person ("for date slips, check the downstream
     buffer before suggesting an escalation"; "keep weekly status under ten lines").
   - **Skill defect:** the method itself got something wrong in a way that would hit anyone (treating a vendor
     forecast as an approval).
4. Log every rejected or corrected item in the Feedback section of the person's own file (resources/templates.md),
   with the reason, as you already do.

## Saving a working rule

- Ask first: "Should I remember this for next time?" Show the rule in one sentence and where it applies.
- Write it as a rule, not a story: no project names, people, quotes or dates unless the rule is about that project.
- Where it goes: a PM's rules go in the Working rules section of their context-graph.md; the leader's go in the
  Working rules section of settings.md. Use the write procedure in resources/files.md.
- Each rule has an ID (W-1, W-2), the rule, where it applies, the date and "confirmed by <person>".
- If you can't write, give the person the rule to paste in, and don't say it will be remembered.

## Using working rules

- Read the person's working rules at the start of every session, with the rest of their file, and follow them.
- A working rule never overrides evidence, the non-negotiable rules in SKILL.md, excluded topics, permissions, or
  what the person asks for right now. If a rule conflicts with one of those, follow the higher one and mention the
  conflict.
- Rules are personal. The leader's rules don't apply to PMs. If the leader wants a team convention, they send it as a
  note (notes-from-leader.md), and each PM chooses whether to add it to their own rules.
- When a rule makes a difference to an answer, say so in a few words ("I checked the buffer first, as you asked").

## Noticing patterns

- When the Feedback section shows the same kind of correction three times (rejections for the same reason, the same
  kind of escalation disputed), suggest a working rule for it.
- When asked "what have you learned?", or after a retrospective, list the working rules with how often each was used
  recently, and offer to remove ones that are stale or that the person keeps overriding. Mark removed rules retired;
  don't delete them.
- Don't ask for feedback after every answer. Ask only when a correction, a close call or an unusual case makes it
  useful.

## Improving the skill for everyone

- Never edit the installed skill, its files, or anyone else's folder to change how the skill works.
- When something looks like a skill defect, tell the person and offer to write a short case for the maintainer, using
  fictional names and numbers only:

```
Skill: Ondatrace shared memory, <agent file>
What happened: <the step and the wrong call, fictionalized>
What should have happened: <the right call and the rule behind it>
Evidence that decides it: <what in the input shows the right call>
```

- The person decides whether to send it. They can open an issue at
  https://github.com/jsconu/Ondatrace-Overview/issues. You never send it yourself, and never include real project
  data.
