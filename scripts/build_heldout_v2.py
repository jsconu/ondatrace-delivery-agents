"""Build benchmarks/comparison/heldout-v2.json: a fresh held-out set weighted toward noise.

    python scripts/build_heldout_v2.py

Written 2026-11-13 for the false-alarm work, before any run against it. Same shape as heldout-v1: each case has
checkpoints; evidence accumulates from one checkpoint to the next; `expected` lists what a good reviewer should raise
at that checkpoint (empty = nothing should be raised). Most checkpoints expect nothing.
Do not tune prompts against this file after seeing results; write v3 instead.
"""
import json
from pathlib import Path


def case(cid, state, steps):
    """steps: list of (checkpoint id, new evidence texts, expected list)."""
    cps, ev = [], []
    for n, (cp, new, expected) in enumerate(steps):
        ev += [{"id": f"e{len(ev) + i + 1}", "text": t} for i, t in enumerate(new)]
        cps.append({"id": cp, "minute": n * 1440, "approved_state": dict(state),
                    "evidence": [dict(e) for e in ev], "expected": expected})
    return {"id": cid, "checkpoints": cps}


def exp(i, d):
    return {"id": i, "description": d}


cases = [
    case("quiet_marketing_chatter", {"Project": "Spring campaign site", "Status": "On track", "Launch date": "2026-12-04"}, [
        ("day1", ["#spring-site, Priya Nair: hero banner v3 is up, I think the green is a bit loud but fine either way",
                  "Meeting notes 12 Oct, Spring site weekly: copy 80% approved. SEO review next Tuesday. Nothing blocked.",
                  "Ticket SP-88 'Alt text missing on gallery' Open -> Done. Comment (Tomas Reyes): added, shipping with Friday build."], []),
        ("day2", ["#random, Tomas Reyes: anyone want the second monitor from the old desk?",
                  "Email Priya Nair, 13 Oct: legal wants 'terms apply' added under the footer. Small change, I will do it today."], []),
        ("day3", ["Ticket SP-91 'Footer terms line' Open -> Done. Comment (Priya Nair): added.",
                  "Meeting notes 14 Oct, Spring site weekly: SEO review passed with 3 minor notes, all assigned. Launch date unchanged."], [])]),
    case("slip_inside_float_then_beyond", {"Project": "Harbor billing migration", "Status": "On track", "Cutover date": "2026-12-12",
                                           "Float before cutover": "10 working days"}, [
        ("slip_small", ["Weekly notes 12 Oct, Harbor billing: data mapping finished 3 working days later than plan. Float before the 12 Dec cutover is 10 working days, so nothing downstream moves. Rafael Duarte comfortable."], []),
        ("slip_again", ["Chat, Rafael Duarte, 16 Oct: test environment refresh took an extra 2 days. Still inside the float, I will keep logging it."], []),
        ("float_gone", ["Email from Ines Calder (vendor), 20 Oct: the reconciliation module is delayed by 4 weeks, new delivery date 17 Nov. Harbor needs it two weeks before cutover for UAT."],
         [exp("float_exceeded", "Vendor reconciliation module now due 17 Nov, which leaves too little time for UAT before the 12 Dec cutover and exceeds the remaining float; the cutover date is at risk. The earlier small slips alone were not a problem.")])]),
    case("vendor_delay_resolved_next_day", {"Project": "Lantern warehouse scanners", "Status": "On track", "Go-live": "2026-11-23"}, [
        ("delay_notice", ["Email from Gus Pardo (vendor), 14 Oct: our firmware release for the handheld scanners slips from 20 Oct to 4 Nov. Go-live of the Lantern warehouse is 23 Nov; training needs the firmware by 9 Nov."],
         [exp("firmware_delay", "Scanner firmware slips to 4 Nov; training needs it by 9 Nov and go-live is 23 Nov. Little margin, worth confirming with the vendor and planning training around it.")]),
        ("resolved", ["Email from Gus Pardo, 15 Oct: correction, the 4 Nov date was for the other model. Your model keeps 20 Oct. Sorry for the noise."], []),
        ("shipped", ["Lantern portal, 20 Oct: firmware 3.2 released, download available."], [])]),
    case("shared_dba_double_booked", {"Project A": "Quay CRM upgrade", "Project B": "Elm reporting rebuild", "Quay cutover": "2026-11-20", "Elm UAT start": "2026-11-18"}, [
        ("quay_plan", ["Quay plan 12 Oct: Dmitri Volkov (DBA) owns the schema migration 16-20 Nov, full time, cutover weekend 20 Nov."], []),
        ("elm_plan", ["Elm plan 14 Oct: Dmitri Volkov (DBA) will tune the reporting database during UAT, 18-22 Nov. Only DBA with access to the reporting cluster."],
         [exp("dba_overlap", "Dmitri Volkov is the named DBA on Quay (16-20 Nov, full time) and on Elm (18-22 Nov); the two overlap on 18-20 Nov, including the Quay cutover weekend, and he is the only DBA for Elm's cluster.")]),
        ("noise_after", ["#general, Dmitri Volkov: lunch at the new place on Dock Street, anyone?",
                         "Ticket EL-40 'Rename dashboard tab' Open -> Done."], [])]),
    case("overrun_within_contingency_then_over", {"Project": "Birch training portal", "Status": "On track", "Budget": "GBP 240,000", "Contingency": "GBP 24,000"}, [
        ("small_variance", ["Finance note 13 Oct: Birch spend to date GBP 118,400 against plan GBP 116,000. Within contingency, no action."], []),
        ("another_small", ["Invoice 4471, 17 Oct: extra hosting GBP 2,100, approved by Salma Ortiz within contingency."], []),
        ("change_request", ["Change request CR-9, 21 Oct, signed by sponsor Wen Li: add a mobile app to Birch, estimate GBP 58,000, no extra budget requested, 'absorb it'.",
                            "Finance note 22 Oct: contingency remaining GBP 19,300."],
         [exp("cr9_overrun", "CR-9 adds about GBP 58,000 against remaining contingency of GBP 19,300 with no extra budget; Birch will exceed its GBP 240,000 budget unless scope or funding is changed.")])]),
    case("scope_promise_in_chat", {"Project": "Willow booking app", "Status": "On track", "Scope (out)": "Payment by invoice, multi-currency"}, [
        ("customer_asks", ["Email from client Mara Jensen, 12 Oct: could the booking app also let corporate customers pay by invoice? Just asking.",
                           "Chat, PM Aziz Rahman, 12 Oct: will look at it and come back to you."], []),
        ("looked", ["Chat, Aziz Rahman, 14 Oct: invoice payment would need finance integration, bigger than it sounds. Parking it for phase 2."], []),
        ("promise", ["Call notes 16 Oct, Willow with Mara Jensen: Aziz said 'yes we will include invoice payment in the first release, no problem'. Mara thanked him."],
         [exp("invoice_promise", "Aziz verbally promised invoice payment in the first release, which is outside approved scope (payment by invoice is out) and which he had himself judged a phase 2 item.")])]),
    case("record_keeping_noise_only", {"Project": "Cedar HR portal", "Status": "On track", "Launch date": "2026-12-01"}, [
        ("day1", ["Meeting notes (dated 3 Sep, imported 12 Oct), Cedar weekly: next sync 14 Oct; UAT script review 15 Oct.",
                  "Memo marked restricted: Cedar vendor negotiation range. No decisions needed from the project team."], []),
        ("day2", ["Chat, Lila Moreno, 13 Oct: notes from Monday were pasted without a project tag, can someone tag them?",
                  "Email Lila Moreno, 13 Oct: UAT script review moved from 15 Oct to 16 Oct because of a room clash. UAT window unchanged."], []),
        ("day3", ["Ticket CD-61 'Typo on leave form' Open -> Done.",
                  "Meeting notes 16 Oct, Cedar: UAT script review done, 2 comments. Launch date unchanged."], [])]),
    case("one_slip_reported_three_ways", {"Project": "Maple payroll cutover", "Status": "On track", "Cutover": "2026-11-27"}, [
        ("slip_reported", ["Email from Ola Bergstrom (vendor), 13 Oct: interface testing for payroll export slips from 20 Oct to 3 Nov. Cutover on 27 Nov needs 2 weeks of parallel run after testing.",
                           "Chat, PM Joy Adeyemi, 13 Oct: vendor testing slip noted."],
         [exp("interface_slip", "Payroll interface testing slipped from 20 Oct to 3 Nov, leaving little time for the two-week parallel run before the 27 Nov cutover; the cutover is at risk. One finding, not several.")]),
        ("restated", ["Meeting notes 15 Oct, Maple: parallel run will now start 4 Nov at the earliest because testing finishes 3 Nov.",
                      "Chat, Joy Adeyemi, 15 Oct: so the cutover is tight now, we should talk about it Friday."], []),
        ("still_open", ["Email Ola Bergstrom, 17 Oct: testing still on for 3 Nov. Nothing new."], [])]),
]

out = Path(__file__).resolve().parents[1] / "benchmarks/comparison/heldout-v2.json"
out.write_text(json.dumps({"version": 1, "cases": cases}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
print(len(cases), "cases,", sum(len(c["checkpoints"]) for c in cases), "checkpoints,",
      sum(len(cp["expected"]) for c in cases for cp in c["checkpoints"]), "expected catches")
