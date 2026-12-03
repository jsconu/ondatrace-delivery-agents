"""Hand-authored, page-specific content for the Sensei mentor widget -- not LLM-generated,
matching this app's own established bias against shipping raw model output as fact for a feature
meant to be a stable, reviewable source of guidance. Each page_key entry has:

- "tips": one short tip per tier ("novice"/"practitioner"/"expert" -- see tiers.py), so the same
  page reads differently depending on how far along the viewer already is. These are appropriately
  app-specific -- explaining what a page/feature does and how to use it well.
- "extended": an "intro" paragraph plus a list of "scenarios" (multiple-choice questions with an
  explanation), shown in the widget's expandable "Learn more" panel. Deliberately NOT app-trivia
  ("what does this button do") -- these test general project-management judgment (status honesty,
  prioritization, resource conflicts, escalation, etc.), loosely themed to the page they appear on,
  since that's real, transferable PM knowledge rather than a quiz about this specific tool.

A page not covered here falls back to PAGE_CONTENT["general"] (routing.py routes any unrecognized
path there) -- Sensei should never render literally nothing, even on a page nobody's hand-authored
content for yet.
"""

from __future__ import annotations

PAGE_CONTENT: dict[str, dict] = {
    "general": {
        "tips": {
            "novice": (
                "Every page here is built around one habit: capture the real status, don't guess "
                "it. When in doubt, look for what's cited, not just what's colored."
            ),
            "practitioner": (
                "Notice which numbers on a page like this are computed from real data versus "
                "narrated by an agent afterward -- the split is intentional, and it's worth "
                "knowing which is which before you act on it."
            ),
            "expert": (
                "As you review a page like this, ask what would have to be true for the "
                "classification shown to be wrong -- that's usually the fastest way to spot a "
                "stale assumption before it costs you a week."
            ),
        },
        "extended": {
            "intro": (
                "pmo-agents deliberately separates \"what the data says\" (computed once, "
                "deterministically) from \"what it means\" (written by an agent afterward). "
                "Getting comfortable with that split is the single most useful habit for using "
                "this tool well -- and it mirrors a broader PM habit: verify before you report."
            ),
            "scenarios": [
                {
                    "question": (
                        "A stakeholder asks for a status update. Everything looks fine, but "
                        "you haven't actually checked in with the team in over a week. What's "
                        "the best practice?"
                    ),
                    "choices": [
                        "Report on track, since nothing bad has been reported",
                        "Do a quick check-in before reporting, since silence isn't the same as confirmed good news",
                        "Wait until something breaks to say anything",
                    ],
                    "correct_index": 1,
                    "explanation": (
                        "Absence of bad news isn't evidence of good news -- a status report "
                        "should reflect verified current state, not an assumption based on quiet."
                    ),
                },
                {
                    "question": "You're not sure whether a risk is worth escalating. What's the better default?",
                    "choices": [
                        "Escalate it and let leadership decide it's not worth their time",
                        "Stay quiet until you're completely certain it matters",
                        "Only escalate if a teammate independently agrees it's serious",
                    ],
                    "correct_index": 0,
                    "explanation": (
                        "Escalating a risk that turns out to be minor costs a few minutes of "
                        "someone's attention; staying quiet on one that turns out to matter costs "
                        "far more. The asymmetry favors raising it."
                    ),
                },
            ],
        },
    },
    "getting_started": {
        "tips": {
            "novice": (
                "Start with one real project instead of trying to set everything up first. The "
                "Intake conversation builds a working charter from a normal conversation -- you "
                "don't need a blank form filled out perfectly before you begin."
            ),
            "practitioner": (
                "Once you have a couple of projects going, check Today regularly -- it surfaces "
                "what actually needs your attention across all of them, so you're not hunting "
                "page to page."
            ),
            "expert": (
                "Consider setting a cadence for Portfolio rollups and Digests early, even before "
                "you feel like you need them -- retrofitting a reporting habit onto a portfolio "
                "that's already sprawling is much harder than starting with one."
            ),
        },
        "extended": {
            "intro": (
                "Most PM tools ask you to structure everything before you can use them. This one "
                "is built to work from a real conversation first, then let structure emerge as "
                "you go -- but the underlying discipline (know your scope, know your stakeholders) "
                "is the same one every project benefits from on day one."
            ),
            "scenarios": [
                {
                    "question": "You're kicking off a new project. What should happen before you start assigning tasks?",
                    "choices": [
                        "Nothing -- speed matters more than process",
                        "A clear charter: scope, objectives, and who the key stakeholders are",
                        "Wait for a full budget to be finalized",
                    ],
                    "correct_index": 1,
                    "explanation": (
                        "Tasks assigned against unclear scope tend to churn later -- a "
                        "lightweight charter up front is cheaper than the rework it prevents."
                    ),
                },
                {
                    "question": "A new PM inherits a project with no documented history. What's the first best practice?",
                    "choices": [
                        "Start fresh and ignore what came before",
                        "Reconstruct the current state (status, risks, stakeholders) before making any changes",
                        "Immediately reassign all open tasks",
                    ],
                    "correct_index": 1,
                    "explanation": (
                        "You can't manage what you don't understand -- establishing the real "
                        "current state comes before intervening in it."
                    ),
                },
            ],
        },
    },
    "project_detail": {
        "tips": {
            "novice": (
                "The \"Run scan\" button is how this page gets real data -- click it any time "
                "you want a fresh Status and Risk check, not just when something feels off."
            ),
            "practitioner": (
                "Compare the Status classification's citation against what you already know "
                "about the project. If they disagree, that's worth investigating -- the rubric "
                "only sees what's in the data, not context you might have from a hallway "
                "conversation."
            ),
            "expert": (
                "Watch for a project sitting at the same status across several scans with no new "
                "citations -- that's often a sign the underlying task/milestone data has gone "
                "stale, not that things are actually steady."
            ),
        },
        "extended": {
            "intro": (
                "This page is deliberately read-mostly: almost nothing here changes data on its "
                "own. Run scan and Generate an update are the two explicit exceptions, both "
                "because a validation user with no cron job needs some way to get real data "
                "flowing."
            ),
            "scenarios": [
                {
                    "question": "A project's status hasn't changed in weeks. What's the best next step?",
                    "choices": [
                        "Assume it's genuinely stable and move on",
                        "Verify whether the lack of change reflects real stability or just stale reporting",
                        "Escalate it immediately without checking further",
                    ],
                    "correct_index": 1,
                    "explanation": (
                        "An unchanging status can mean real stability or a reporting gap -- the "
                        "responsible move is to check which one it actually is."
                    ),
                },
                {
                    "question": "You discover a project is over budget. What's the best practice before deciding what to do?",
                    "choices": [
                        "Cut scope immediately without investigating why",
                        "Understand what actually drove the overrun before choosing a response",
                        "Hide it until the next scheduled review",
                    ],
                    "correct_index": 1,
                    "explanation": (
                        "The right corrective action depends entirely on the cause -- scope "
                        "creep, underestimation, and unplanned costs each call for a different fix."
                    ),
                },
            ],
        },
    },
    "task_updates": {
        "tips": {
            "novice": (
                "Each pending suggestion here was generated from a real task's own update "
                "history -- read the rationale before approving, it usually cites the exact "
                "evidence."
            ),
            "practitioner": (
                "Rejecting a suggestion is just as valuable as approving one -- it keeps the "
                "audit trail honest and signals the agent's reasoning wasn't quite right for "
                "this task."
            ),
            "expert": (
                "If you're consistently rejecting the same kind of suggestion, that's a signal "
                "to revisit the underlying detection approach rather than just rejecting case by "
                "case forever."
            ),
        },
        "extended": {
            "intro": (
                "Task Update Agent never edits a task silently -- every proposed change here is "
                "either something you explicitly approve, or (on an autonomous project) "
                "something the agent applies on your behalf, always leaving a record either way. "
                "The underlying discipline -- specific, verifiable status over vague reassurance "
                "-- applies whether or not an agent is involved."
            ),
            "scenarios": [
                {
                    "question": "A task update says \"in progress\" with no other detail. What's the best practice?",
                    "choices": [
                        "Accept it as-is",
                        "Ask for a specific, verifiable detail (what's done, what's blocking, expected finish)",
                        "Mark the task done to keep momentum",
                    ],
                    "correct_index": 1,
                    "explanation": (
                        "A vague status is barely more useful than no status -- a good update is "
                        "specific enough that someone else could verify it."
                    ),
                },
                {
                    "question": "You notice the same task has been reopened several times. What's the best practice?",
                    "choices": [
                        "Ignore it -- tasks get reopened sometimes",
                        "Treat repeated reopening as a signal worth investigating -- it often points to unclear acceptance criteria or an estimation problem",
                        "Reassign it without discussion",
                    ],
                    "correct_index": 1,
                    "explanation": (
                        "A pattern of reopening is rarely random -- it's usually a symptom of "
                        "ambiguous requirements or a deeper process issue worth naming."
                    ),
                },
            ],
        },
    },
    "backlog": {
        "tips": {
            "novice": (
                "Priority rank here is computed, not guessed -- it comes from a real scoring "
                "formula (value, effort, urgency), not a gut feeling entered by hand."
            ),
            "practitioner": (
                "A customer-facing item gets a real priority boost in the scoring formula -- if "
                "something customer-visible seems ranked lower than you'd expect, check whether "
                "it's actually flagged that way."
            ),
            "expert": (
                "Watch the health summary's stale/orphaned counts over time, not just once -- a "
                "backlog that's healthy today but trending toward more orphaned items is an "
                "early signal grooming is falling behind."
            ),
        },
        "extended": {
            "intro": (
                "Backlog/BA never invents scope -- every item traces back to either the original "
                "charter or an inbound request, and anything that doesn't clearly fit gets "
                "queued for a human decision instead of being silently added. Good prioritization "
                "judgment matters whether a person or an agent is doing the ranking."
            ),
            "scenarios": [
                {
                    "question": (
                        "Two backlog items have similar effort, but one clearly matters more to "
                        "a real customer. Which should usually rank higher?"
                    ),
                    "choices": [
                        "Whichever was requested first",
                        "The one with clearer customer impact, all else being equal",
                        "Whichever is easier to explain in a meeting",
                    ],
                    "correct_index": 1,
                    "explanation": (
                        "Value to the people who actually use the product is one of the "
                        "strongest, most defensible prioritization signals."
                    ),
                },
                {
                    "question": "A stakeholder insists a new request is \"obviously in scope.\" What's the best practice?",
                    "choices": [
                        "Add it immediately since they're a stakeholder",
                        "Check it against the documented scope/charter before deciding",
                        "Refuse it outright without discussion",
                    ],
                    "correct_index": 1,
                    "explanation": (
                        "Scope decisions should trace back to what was actually agreed, not to "
                        "who's asking loudest in the moment."
                    ),
                },
            ],
        },
    },
    "resources": {
        "tips": {
            "novice": (
                "Logging time here (even roughly) is what makes the Budget numbers on Project "
                "Detail real instead of empty -- it's worth doing consistently, not just when "
                "something's over budget."
            ),
            "practitioner": (
                "An allocation's date range matters for conflict detection -- if someone's "
                "committed hours don't have an end date, they'll keep counting against every "
                "future portfolio capacity check until you close it out."
            ),
            "expert": (
                "Cross-check resource allocations against the Portfolio page's capacity-conflict "
                "findings periodically -- an overloaded person often shows up there before it "
                "shows up as a missed deadline."
            ),
        },
        "extended": {
            "intro": (
                "Resource and budget tracking here is intentionally manual, not auto-derived -- "
                "there's no integration guessing at hours or spend, so the numbers are only as "
                "good as what gets logged. The judgment calls underneath (real availability, "
                "trend-based forecasting) are classic PM fundamentals, not app-specific ones."
            ),
            "scenarios": [
                {
                    "question": (
                        "A team member is allocated 100% to your project, but you suspect "
                        "they're also heavily committed elsewhere. What's the best practice?"
                    ),
                    "choices": [
                        "Assume the allocation number is accurate",
                        "Confirm their real, current commitments across all their work before planning around them",
                        "Add more work to test their capacity",
                    ],
                    "correct_index": 1,
                    "explanation": (
                        "An allocation on paper doesn't guarantee real availability -- "
                        "overcommitment is one of the most common, most avoidable causes of "
                        "schedule slip."
                    ),
                },
                {
                    "question": "Your project is at 80% of budget with 50% of scope delivered. What's the best next step?",
                    "choices": [
                        "Keep going and hope it evens out",
                        "Reforecast now, based on actual burn rate, rather than waiting for the number to look worse",
                        "Wait until the budget is fully spent to react",
                    ],
                    "correct_index": 1,
                    "explanation": (
                        "Trend-based reforecasting catches a budget problem while there's still "
                        "time to act on it."
                    ),
                },
            ],
        },
    },
    "schedule": {
        "tips": {
            "novice": (
                "A task needs both a planned start and a due date to render as a real bar on the "
                "Gantt chart -- one date alone shows as a point marker instead."
            ),
            "practitioner": (
                "Dependencies here can cross projects, not just tasks within one project -- "
                "worth checking Portfolio's cross-project dependency findings if a task here "
                "feels blocked by something outside this project."
            ),
            "expert": (
                "Toggle between Waterfall and Agile (Backlog) views for the same project "
                "regularly -- a schedule that looks fine as dates can still be a backlog with "
                "alarming rank/priority churn underneath, and vice versa."
            ),
        },
        "extended": {
            "intro": (
                "This is one of the few places in the app where a human directly schedules work "
                "-- most other pages read from what's already tracked in tasks and milestones. "
                "Critical-path reasoning and resource-conflict awareness are classic scheduling "
                "skills that apply here exactly as they would in any other tool."
            ),
            "scenarios": [
                {
                    "question": "A task on the critical path slips by a few days. What's the best practice?",
                    "choices": [
                        "Ignore it if it's a short slip",
                        "Recalculate the downstream impact immediately -- a critical-path slip moves the whole finish date",
                        "Only worry about it if it slips by more than a week",
                    ],
                    "correct_index": 1,
                    "explanation": (
                        "By definition, a critical-path task has zero slack -- any delay there "
                        "is a delay to the project, not just to that task."
                    ),
                },
                {
                    "question": "Two teams both depend on the same shared resource at the same time. What's the best practice?",
                    "choices": [
                        "Let them sort it out informally",
                        "Surface the conflict explicitly and resequence before it causes a real delay",
                        "Assume it'll resolve itself",
                    ],
                    "correct_index": 1,
                    "explanation": (
                        "Resource conflicts rarely resolve themselves quietly -- naming the "
                        "conflict early is what actually prevents the delay."
                    ),
                },
            ],
        },
    },
    "ranking": {
        "tips": {
            "novice": (
                "Points here reflect real actions you took in the app (reviewing suggestions, "
                "logging time, resolving issues) -- there's no leaderboard against anyone else, "
                "it's just your own progress."
            ),
            "practitioner": (
                "The next badge suggestion links straight to a real, relevant action on an "
                "actual project -- following it is usually the fastest way to close the gap, not "
                "busywork."
            ),
            "expert": (
                "The theme unlocked at each level is randomly assigned the first time you reach "
                "it and then locked in for good -- so \"un-assigning\" a theme you don't like "
                "isn't possible; focus on winning the quest for whichever one you get."
            ),
        },
        "extended": {
            "intro": (
                "Gamification here is deliberately personal-only: no org leaderboard, no "
                "comparison to teammates. The whole point is to make the actual PM habits "
                "(reviewing suggestions, keeping data current, closing the loop) feel a little "
                "more rewarding -- which mirrors a real question every PM eventually faces: how "
                "do you sustain good habits and recognize good work on a real team?"
            ),
            "scenarios": [
                {
                    "question": "What's a healthy way to use recognition on a real team, not just in an app?",
                    "choices": [
                        "Compare people publicly to create competition",
                        "Recognize consistent, real behaviors (keeping data current, closing the loop) rather than just outcomes",
                        "Only ever reward the single highest performer",
                    ],
                    "correct_index": 1,
                    "explanation": (
                        "Recognizing the habits that lead to good outcomes -- not just who got "
                        "lucky with an easy project -- reinforces the right behavior more "
                        "reliably than outcome-only praise."
                    ),
                },
                {
                    "question": (
                        "You've built a good habit of reviewing suggestions and updating status "
                        "regularly. What's the best practice as your workload grows?"
                    ),
                    "choices": [
                        "Drop the habit under time pressure",
                        "Protect the habit deliberately -- it's usually cheapest to maintain before things get busy, not after",
                        "Only do it when someone specifically asks",
                    ],
                    "correct_index": 1,
                    "explanation": (
                        "The habits that keep a project honest are the first things people cut "
                        "under pressure -- and the first thing that should have been protected "
                        "instead."
                    ),
                },
            ],
        },
    },
    "portfolio": {
        "tips": {
            "novice": (
                "The health buckets here (on_track/at_risk/off_track/etc.) always add up to your "
                "total project count -- if a number here surprises you, it's worth clicking into "
                "the actual project rather than trusting the label alone."
            ),
            "practitioner": (
                "\"Attention needed\" ranks by a real computed score, not just severity -- a "
                "customer-facing issue can outrank a technically worse but internal-only one. "
                "Read the reasons list, not just the rank."
            ),
            "expert": (
                "Cross-project findings (resource conflicts, dependency chains) only surface "
                "here, never on a single project's own page -- make Portfolio a regular stop "
                "even if every individual project looks fine on its own."
            ),
        },
        "extended": {
            "intro": (
                "Portfolio rollups intentionally aggregate rather than re-derive -- everything "
                "shown here traces back to a specific project's own Status/Risk/Issue output, "
                "never a fresh judgment made only at the portfolio level. Deciding what deserves "
                "attention first across many projects at once is a core portfolio-management "
                "skill, not something specific to this tool."
            ),
            "scenarios": [
                {
                    "question": (
                        "One project in your portfolio is technically low severity but affects "
                        "a real customer; another is more severe but purely internal. Which "
                        "usually deserves attention first?"
                    ),
                    "choices": [
                        "Always the more technically severe one",
                        "Often the customer-facing one -- impact to real users is a strong, separate signal from raw severity",
                        "Whichever was reported first",
                    ],
                    "correct_index": 1,
                    "explanation": (
                        "Severity and who's affected are different questions -- a lower-severity, "
                        "customer-visible issue can be more urgent than a worse but invisible one."
                    ),
                },
                {
                    "question": "Several projects in a portfolio haven't been checked on recently. What's the best practice?",
                    "choices": [
                        "Assume no news is good news across the board",
                        "Treat \"no recent data\" as its own risk category, distinct from actually being on track",
                        "Deprioritize checking on them further",
                    ],
                    "correct_index": 1,
                    "explanation": (
                        "A portfolio with stale data isn't a healthy portfolio -- it's an "
                        "unmeasured one, which is its own risk."
                    ),
                },
            ],
        },
    },
}


def content_for(page_key: str) -> dict:
    return PAGE_CONTENT.get(page_key, PAGE_CONTENT["general"])
