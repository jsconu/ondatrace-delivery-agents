# File templates

Create each file from its template during setup. Plain Markdown, UTF-8. Dates as YYYY-MM-DD.

## roster.md (workspace folder, leader only)

```
# Roster

leader: <name>, <work email>
backup_owner: <name, work email, or none>
updated: <date>

| PM | Work email | Folder | Projects | Status | Since | Access checked |
| --- | --- | --- | --- | --- | --- | --- |
| Priya Shah | priya@example.com | pm-priya-shah | ATLAS, ORION | active | 2026-12-04 | 2026-12-04 |
```

Status: invited, active, left. Keep people who left, with the date, for the record.

## settings.md (workspace folder, leader only)

```
# Workspace settings

excluded_topics: HR and performance; pay; health; legal matters; personal life; confidential agreements; <more>
share_up_rhythm: <e.g. before Monday's leadership meeting>
last_merge: <date>

## Feedback
- <item ID>: rejected | corrected — <reason>, <date>

## Working rules
- W-1 <one-sentence rule> — applies to: <situations>; confirmed by <leader>, <date>; status: active | retired

## Views
- name: Portfolio view
  sections: leadership-decisions, at-a-glance, cross-project-risks, decisions-to-review, coverage
  projects: all
```

## portfolio-graph.md (workspace folder, leader only)

```
# Portfolio graph

updated: <date>

## Projects
| ID | Name | PM | State | Next key date | Main reason |
| --- | --- | --- | --- | --- | --- |

## Cross-project links
- L-1: <ATLAS> -> <ORION>: <dependency | sequence | shared resource | shared commitment>: <what depends on what> (confirmed | inferred) — from: <item IDs>

## Facts
- portfolio-<key>: <one sentence with names and dates> — from: <S-IDs> — since: <date> (retired <date>, <reason>)

## Decisions
### D-1 <what was decided>
- decided by / on: <who>, <date>
- options: <...>
- rationale: <...>
- expected outcome: <...>
- review date: <date>
- outcome: not yet | improved | succeeded | mixed | failed | no evidence — <evidence, date>

## Lessons
- <lesson, shared by <PM folder> from <project> retrospective, <date>>

## Items
### P-1 <short title>
- key: <stable insight key>
- type: risk | issue | decision-needed | contradiction | overcommitment | help-needed
- projects: <IDs>
- severity: high | medium | low — <reason>
- threatens: <kind>: <what> — <broken | will break> — due <date>, expected <date>
- takeaway: <one or two sentences, no quotes>
- action: <next step, with the people side>
- ask of leader: <if any>
- origin: <pm folder> <shared-up item ID>, <date shared>
- look again: <date, what to check>
- status: open | watching | closed (<date, reason, evidence>)
```

## context-graph.md (PM folder)

```
# Context graph: <PM name>

updated: <date>
allowed_sources:
- <Teams channel / SharePoint folder / Jira project / meeting series, with link>

## Projects
### ATLAS — <name>
- state: draft | active | closed (<date>)
- aliases: <other names>
- sponsor: <name or role, if a source states it>
- status: <on track | at risk | off track | can't tell> on <date> — <citations> (agents/status.md)
- thresholds: <only if changed from agents/status.md>
- agreed scope: <short list, with source>
- budget: <approved amount, currency, source> — spend: <latest, source>
- commitments:
  - <milestone>: <date> (confirmed by <who>, <source link>) — history: <earlier dates, when and why they moved>
- work: <key tasks or milestones being tracked, each with owner, status, due date, last update>
- depends on: <project or team, what, by when>
- feeds: <who waits on this>

## Facts
- atlas-<key>: <one sentence with names and dates> — kind: dependency | commitment | assignment | date | change | other — <source, date> (retired <date>, <correcting source>)

## Claims
- C-1: <who> said <literal value> about <what>, <source, date>

## Items
### A-1 <short title>
- key: <stable key>
- type: signal | risk | issue | contradiction | proposal | integrity
- project: ATLAS
- status: reported | inferred | confirmed | needs recheck | closed (<date, evidence>)
- severity: high | medium | low — <reason>
- threatens: <kind>: <what> — <broken | will break | exposed> — due <date>, expected <date>
- detail: <what happened, may include short quotes from sources only the PM can read>
- evidence: <source links, dates>
- facts: <fact keys it rests on>
- next step: <who does what by when, with the people side>
- look again: <date, what to check> | snoozed until <date>
- follow-up drafted: <date, to whom>
- shared up: no | <shared-up item ID>

## Proposals
### PR-1 <field or relationship> on <project>: <current> -> <proposed>
- evidence, assumptions, uncertainty: <...>
- impact: time <...>, budget <...>, scope <...>; newly squeezed downstream: <...>
- status: waiting | accepted (<date, by>) | rejected (<date, reason>) | deferred (<until>)

## Decisions
### D-1 <what was decided>
- project: ATLAS
- decided by / on: <who>, <date>
- options, rationale: <...>
- expected outcome: <...>
- review date: <date>
- follow-through: <where it needs to land, and what each place showed last, with date>
- outcome: not yet | improved | succeeded | mixed | failed | no evidence — <evidence, date>

## Feedback
- <item or proposal ID>: rejected | corrected — <reason>, <date>

## Working rules
- W-1 <one-sentence rule> — applies to: <situations>; confirmed by <PM>, <date>; status: active | retired

## Dashboard
sections: needs-you-now, status, dates, dependencies, decisions, recent, shared, coverage
recent_days: 14
```

## shared-up.md (PM folder)

```
# Shared with the leader: <PM name>

Only items listed here are read by the leader's Claude. Each one was approved by <PM name>.

### S-1 <short title>
- shared: <date>
- project: ATLAS
- type: risk | issue | decision-needed | help-needed | update
- severity: high | medium | low — <reason>
- takeaway: <one or two sentences, no quotes, no names of people quoted>
- ask of leader: <if any>
- from: <context graph item ID>
- status: open | withdrawn (<date>) | resolved (<date>)
```

## notes-from-leader.md (PM folder)

```
# Notes from the leader

### N-1 <date>
- about: <S-ID or project>
- note: <decision, question or request>
```
