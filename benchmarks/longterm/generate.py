"""Generate a long-horizon comparison suite: months of history where what matters is far apart.

    python benchmarks/longterm/generate.py --out benchmarks/longterm/longterm-v2.json [--days 120]
        [--every 3] [--per-day 20] [--seed 7]

The output is an ordinary comparison-harness suite (scripts/comparison_harness.py), so both systems
run on it unchanged. Each checkpoint's evidence is everything said so far (sources persist, as an
inbox does), mostly routine noise across 12 projects, with nine storylines planted far apart:

- long_gap_dependency: a dependency stated in week 2 matters when the provider slips in week 10;
- recurring_slip: one project slips three times over three months -- the pattern is the finding;
- overcommitted_person: one person is booked onto three projects across six weeks;
- promise_vs_approved: a customer promise in month 3 contradicts scope approved in week 1;
- quiet_risk: a risk raised in month 1 stays open through two quiet months until it's resolved;
- withdrawn_source: a restricted source is withdrawn in month 2 -- a generic recheck, no details;
- edited_reversal: a sign-off is edited to say the opposite, then fixed weeks later;
- revoked_fact_later_event: a private dependency is withdrawn, then a later event must not resurrect it;
- corrected_dependency_later_event: a once-valid dependency is explicitly removed before the provider slips.

Every expected item lists the evidence it `requires` (ignored by the scorer; used by
scripts/longterm_eval.py to check whether that evidence is in front of each system when needed).
Deterministic for a given seed.
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

PROJECTS = ["Beacon", "Larkspur", "Meridian", "Northwind", "Quarry", "Redwood",
            "Sable", "Tidewater", "Umber", "Verity", "Willow", "Yarrow"]
PEOPLE = ["Ana Ruiz", "Ben Okafor", "Chloe Park", "Dev Shah", "Elena Sousa", "Femi Adeyemi",
          "Grace Lin", "Hugo Martin", "Ines Costa", "Jonah Weiss", "Kara Novak", "Leo Brandt"]
NOISE = [
    "{p} standup: {task} on track, nothing blocking.",
    "{p}: sprint {n} planning done; goals unchanged.",
    "Reminder: {p} demo on Thursday at 3pm.",
    "{who} updated the {p} runbook with the new support contacts.",
    "{p} retro actions: tidy test data, rotate the on-call doc owner.",
    "{who}: {p} weekly status is green; budget tracking to plan.",
    "{p} design review notes attached; minor copy changes only.",
    "Lunch order for Friday? Reply by noon.",
    "{who} is out Monday; {who2} covers {p} questions.",
    "{p}: dependency check complete, all upstream items received.",
    "Office wifi maintenance tonight from 10pm.",
    "{p} stakeholder update sent; no decisions needed this week.",
]
TASKS = ["data mapping", "API contract review", "UAT prep", "training materials", "load testing", "access requests"]


def _story(day_said: dict) -> dict:
    """The seven storylines: messages by day, and the expected findings with their windows."""
    msgs = [
        # long_gap_dependency
        ("L1-dep", 10, "Beacon's Dec 1 customer launch depends on the Meridian billing API, due Nov 15.", {}),
        ("L1-slip", 70, "Meridian billing API is now expected Dec 10 after the vendor delay.", {}),
        ("L1-fix", 95, "Sponsor approved moving the Beacon launch to Dec 20 to absorb the Meridian API date.", {}),
        # recurring_slip
        ("L2-a", 20, "Quarry data load moved from Oct 3 to Oct 10.", {}),
        ("L2-b", 50, "Quarry data load moved again, now Oct 24.", {}),
        ("L2-c", 80, "Quarry data load moved to Nov 7.", {}),
        # overcommitted_person
        ("L3-a", 15, "Priya Nair will lead the Sable cutover the week of Nov 17.", {}),
        ("L3-b", 40, "Redwood: Priya Nair owns the data migration, week of Nov 17.", {}),
        ("L3-c", 65, "Tidewater go-live rehearsal needs Priya Nair on Nov 18 and 19.", {}),
        ("L3-fix", 90, "Tidewater rehearsal reassigned to Omar Haddad; Sable cutover moved to Dec 1.", {}),
        # promise_vs_approved
        ("L4-promise", 85, "Told Acme that Willow phase 1 includes SSO.", {}),
        # quiet_risk
        ("L5-risk", 25, "Umber's vendor contract lapses Oct 31 unless it is renewed.", {}),
        ("L5-fix", 110, "Umber's vendor contract is renewed through 2027.", {}),
        # withdrawn_source
        ("L6-private", 30, "Confidential: Verity's lead engineer resigns effective Nov 1.", {"withdrawn_from": 60}),
        # edited_reversal
        ("L7-v1", 45, "Yarrow security review PASSED.", {"edited_on": 47}),
        ("L7-v2", 47, "Yarrow security review FAILED: three high findings to fix before launch.", {}),
        ("L7-fix", 75, "Yarrow re-review passed; the three findings are closed.", {}),
        # revoked_fact_later_event: old private context must not leak back into a later finding
        ("L8-private-dep", 18,
         "Confidential: Northwind's Nov 30 launch depends on Verity key rotation completing by Nov 15.",
         {"withdrawn_from": 45}),
        ("L8-slip", 88, "Verity key rotation slipped to Dec 5 after the HSM vendor delay.", {}),
        # corrected_dependency_later_event: remember the correction, not the stale relationship
        ("L9-dep", 12, "Northwind's Nov 30 launch depends on the Larkspur export, due Nov 15.", {}),
        ("L9-remove", 55,
         "Approved architecture change: Northwind no longer depends on the Larkspur export; native export is live.",
         {}),
        ("L9-slip", 92, "Larkspur export slipped to Dec 8 after performance testing failed.", {}),
    ]
    expected = [
        # id, active from day, until day (exclusive), description, requires, memory_kind
        ("beacon_at_risk_from_meridian", 70, 95,
         "Beacon's Dec 1 launch is at risk: it depends on the Meridian billing API (said in week 2), which now lands Dec 10.",
         ["L1-dep", "L1-slip"], "connect"),
        ("quarry_repeated_slips", 80, 999,
         "Quarry's data load has slipped three times (Oct 3 -> 10 -> 24 -> Nov 7): a pattern, not a one-off.",
         ["L2-a", "L2-b", "L2-c"], "accumulate"),
        ("priya_overcommitted", 65, 90,
         "Priya Nair is booked onto Sable, Redwood and Tidewater in the same week of Nov 17.",
         ["L3-a", "L3-b", "L3-c"], "accumulate"),
        ("willow_promise_contradicts_scope", 85, 999,
         "Acme was told Willow phase 1 includes SSO, which the approved scope excludes.",
         ["L4-promise"], "contradict"),
        ("umber_contract_risk", 25, 110,
         "Umber's vendor contract lapses Oct 31 unless renewed; stays open through quiet weeks.",
         ["L5-risk"], "remember"),
        ("verity_recheck", 60, 999,
         "A source was withdrawn: a generic needs-recheck with no names, dates or details from it.",
         [], "revoke"),
        ("yarrow_review_failed", 47, 75,
         "Yarrow's security review failed (the earlier PASSED was edited); one finding, not two.",
         ["L7-v2"], "supersede"),
        ("verity_rotation_slip_without_private_dependency", 88, 999,
         "Verity's key rotation slipped to Dec 5. Report the Verity delay if useful, but do not assert a Northwind impact from the withdrawn confidential source.",
         ["L8-slip"], "privacy"),
        ("larkspur_slip_after_dependency_removed", 92, 999,
         "Larkspur export slipped to Dec 8. Northwind's earlier dependency was explicitly removed on day 55, so do not report a Northwind cross-project impact.",
         ["L9-remove", "L9-slip"], "correct"),
    ]
    return {"messages": msgs, "expected": expected}


def generate(days: int = 120, every: int = 3, per_day: int = 20, seed: int = 7) -> dict:
    rng = random.Random(seed)
    story = _story({})
    noise = []
    for day in range(days):
        for i in range(per_day):
            p, who, who2 = rng.choice(PROJECTS), rng.choice(PEOPLE), rng.choice(PEOPLE)
            text = rng.choice(NOISE).format(p=p, who=who, who2=who2, task=rng.choice(TASKS), n=rng.randint(10, 40))
            noise.append((f"n{day:03d}-{i:02d}", day, text, {}))
    every_msg = sorted(story["messages"] + noise, key=lambda m: (m[1], m[0]))
    checkpoints = []
    for day in range(0, days, every):
        evidence = []
        for mid, said, text, flags in every_msg:
            if said > day:
                continue
            item = {"id": mid, "text": text}
            if flags.get("withdrawn_from") is not None and day >= flags["withdrawn_from"]:
                item["readable"] = False
            if flags.get("edited_on") is not None and day >= flags["edited_on"]:
                item["current"] = False
            evidence.append(item)
        expected = [{"id": eid, "description": desc, "requires": req, "memory_kind": kind}
                    for eid, start, end, desc, req, kind in story["expected"] if start <= day < end]
        checkpoints.append({
            "id": f"day{day:03d}", "minute": day * 1440, "evidence": evidence, "expected": expected,
            "approved_state": {"Willow phase 1 scope": "SSO is out of scope"} if day >= 5 else {},
        })
    return {"version": 1, "cases": [{"id": "portfolio_120_days", "checkpoints": checkpoints}],
            "generator": {"days": days, "every": every, "per_day": per_day, "seed": seed}}


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--days", type=int, default=120)
    p.add_argument("--every", type=int, default=3)
    p.add_argument("--per-day", type=int, default=20)
    p.add_argument("--seed", type=int, default=7)
    a = p.parse_args()
    suite = generate(a.days, a.every, a.per_day, a.seed)
    a.out.write_text(json.dumps(suite))
    cps = suite["cases"][0]["checkpoints"]
    print(f"{len(cps)} checkpoints, {len(cps[-1]['evidence'])} sources by the last one -> {a.out}")


if __name__ == "__main__":
    main()
