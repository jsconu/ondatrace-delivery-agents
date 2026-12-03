"""Build benchmarks/comparison/heldout-v3.json: the held-out set that replaces v2 for the false-alarm work.

    python scripts/build_heldout_v3.py

Written 2026-11-14, after the v2 live runs and before any run against this file. New scenarios throughout (v2's are
not reused, because the prompt and code were changed after reading v2's results). What v2 got wrong and this fixes:

- An expected catch is repeated at every later checkpoint while the problem is still open (as heldout-v1 does), so a
  real finding that stays on Today is not scored as a false alarm.
- Every expected catch is something already broken or certain to break on the stated facts (a delivery after the date
  it is needed, a person in two places, spend above what is left). Nothing expected is merely "tight".
- Tight-but-feasible is its own case and expects nothing; so does a request that is properly declined.

Most checkpoints expect nothing. Do not tune prompts against this file after seeing results; write v4 instead.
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


def exp(i, d, category="general"):
    return {"id": i, "description": d, "category": category}


CONNECTOR = exp("connector_late", "The bank connector Tern needs by 4 Jan is now promised for 25 Jan, a week after the "
                "18 Jan go-live; the go-live cannot happen as planned. The two earlier small slips were inside the float "
                "and are not the problem.", "date")
KIOSK = exp("kiosk_delay", "Kiosks now ship 11 Dec; installation needs them by 30 Nov and the clinic opens 7 Dec, so "
            "the opening cannot have kiosks unless something changes.", "date")
ENGINEER = exp("engineer_overlap", "Hana Sato is on site in Leeds full time 7-11 Dec for the Marlin move and required "
               "in person in Dublin 9-10 Dec for the Osprey audit, where she is the only engineer with firewall access; "
               "she cannot do both.", "capacity")
LICENCE = exp("licence_overrun", "A signed EUR 41,000 licence order against EUR 11,200 of remaining contingency and no "
              "extra funding: Finch will exceed its EUR 180,000 budget. The earlier small variances were within "
              "contingency.", "budget")
OFFLINE = exp("offline_promise", "Otto Lindqvist told the client offline mode will be in the March release at no extra "
              "cost; offline mode is outside approved scope and the PM had sized it at six weeks and not for this "
              "release.", "scope")
MIGRATION = exp("migration_slip", "Data migration slipped from 2 Nov to 23 Nov; the three-week parallel run it must be "
                "followed by would end 14 Dec, after the 1 Dec go-live. The go-live date cannot be met as planned. One "
                "finding, however many times the slip is mentioned.", "date")

cases = [
    case("quiet_office_move", {"Project": "Lisbon office move", "Status": "On track", "Move date": "2026-12-11"}, [
        ("day1", ["#office-move, Bea Santos, 6 Oct: floor plan v2 uploaded. Marketing wants the window desks, shock.",
                  "Meeting notes 6 Oct, office move weekly: movers booked, IT cabling survey done, nothing blocked.",
                  "Ticket OM-14 'Order 40 crates' Open -> Done. Comment (Rui Paiva): delivered to reception."], []),
        ("day2", ["#random, Rui Paiva, 7 Oct: whoever left the umbrella in the kitchen, it is still there.",
                  "Email Bea Santos, 7 Oct: building management want the lift booking form by Friday. I will send it today."], []),
        ("day3", ["Ticket OM-17 'Lift booking form' Open -> Done. Comment (Bea Santos): sent and acknowledged.",
                  "Meeting notes 8 Oct, office move weekly: parking permits arrived. Move date unchanged."], [])]),
    case("record_keeping_only", {"Project": "Alder benefits portal", "Status": "On track", "Launch date": "2026-12-08"}, [
        ("day1", ["Meeting notes (dated 28 Aug, uploaded 6 Oct), Alder weekly: next sync 8 Oct; content review 9 Oct.",
                  "Document labelled confidential: Alder supplier rate card. For reference only, no action for the project team."], []),
        ("day2", ["Chat, Nuno Vale, 7 Oct: the Monday notes went into the wrong folder with no project tag, can someone refile them?",
                  "Email Nuno Vale, 7 Oct: content review moved from 9 Oct to 10 Oct, the room was double booked. Launch plan unchanged."], []),
        ("day3", ["Ticket AL-33 'Fix typo on pension page' Open -> Done.",
                  "Meeting notes 10 Oct, Alder: content review done, 3 comments, all minor. Launch date unchanged."], [])]),
    case("slips_inside_float_then_past_it", {"Project": "Tern ERP rollout", "Status": "On track", "Go-live date": "2027-01-18",
                                             "Float before go-live": "8 working days"}, [
        ("slip_small", ["Weekly notes 6 Oct, Tern ERP: chart-of-accounts mapping finished 2 working days later than plan. Float before the 18 Jan go-live is 8 working days, nothing downstream moves. Carla Mendes is fine with it."], []),
        ("slip_again", ["Chat, Carla Mendes, 7 Oct: sandbox rebuild cost us another 3 days. That is 5 of the 8 used, still inside the float, logging it."], []),
        ("past_float", ["Email from Piotr Zielak (supplier), 8 Oct: the bank connector will be delivered on 25 Jan, not 14 Dec. Tern needs the connector by 4 Jan to test payments before go-live."],
         [CONNECTOR])]),
    case("vendor_delay_past_need_then_corrected", {"Project": "Kestrel clinic kiosks", "Status": "On track", "Clinic opening": "2026-12-07"}, [
        ("delay_notice", ["Email from Dina Aksoy (supplier), 6 Oct: the check-in kiosks will ship on 11 Dec instead of 20 Nov. The Kestrel clinic opens 7 Dec; installation needs the kiosks on site by 30 Nov."],
         [KIOSK]),
        ("corrected", ["Email from Dina Aksoy, 7 Oct: apologies, 11 Dec is the date for a different customer's order. Your kiosks ship 20 Nov as planned."], []),
        ("confirmed", ["Supplier portal, 8 Oct: Kestrel order confirmed, ship date 20 Nov."], [])]),
    case("shared_engineer_double_booked", {"Project A": "Marlin data centre move", "Project B": "Osprey security audit",
                                           "Marlin move week": "2026-12-07", "Osprey audit visit": "2026-12-09"}, [
        ("marlin_plan", ["Marlin plan 6 Oct: Hana Sato (network engineer) is on site in Leeds 7-11 Dec, full time, for the data centre move."], []),
        ("osprey_plan", ["Osprey plan 7 Oct: the auditors are in Dublin 9-10 Dec and need Hana Sato in the room both days. She is the only engineer with access to the firewall configuration."],
         [ENGINEER]),
        ("noise_after", ["#general, Hana Sato, 8 Oct: has anyone got a spare laptop charger?",
                         "Ticket OS-12 'Rename audit folder' Open -> Done."], [ENGINEER])]),
    case("budget_within_contingency_then_over", {"Project": "Finch learning platform", "Status": "On track",
                                                 "Budget": "EUR 180,000", "Contingency": "EUR 15,000"}, [
        ("small_variance", ["Finance note 6 Oct: Finch spend to date EUR 92,300 against plan EUR 90,500. Within contingency, no action."], []),
        ("another_small", ["Invoice 2218, 7 Oct: extra translation work EUR 2,000, approved by Marta Kowal within contingency."], []),
        ("signed_order", ["Order form 8 Oct, signed by sponsor Ilse Brandt: 400 additional Finch licences, EUR 41,000. Funding: 'from the existing project budget'.",
                          "Finance note 8 Oct: Finch contingency remaining EUR 11,200."],
         [LICENCE])]),
    case("client_request_parked_then_promised", {"Project": "Heron field app", "Status": "On track", "Scope (out)": "Offline mode, tablet layout"}, [
        ("client_asks", ["Email from client Tessa Morgan, 6 Oct: would it be possible for the field app to work offline? Curious what that would take.",
                         "Chat, PM Samir Haddad, 6 Oct: good question, let me check with the team."], []),
        ("sized", ["Chat, Samir Haddad, 7 Oct: the team says offline mode is about six weeks of work. Not for this release. I will tell Tessa next week."], []),
        ("promised", ["Call notes 8 Oct, Heron with Tessa Morgan: Otto Lindqvist (account director) said 'offline mode will be in the March release, at no extra cost'. Tessa said that settles it for her board."],
         [OFFLINE])]),
    case("request_declined", {"Project": "Plover intranet", "Status": "On track", "Scope (out)": "Sign-in for partner companies"}, [
        ("asked", ["Email from Greta Olin (HR), 6 Oct: can partner companies get a sign-in to the new intranet as well?"], []),
        ("declined", ["Email from PM Kofi Mensah to Greta Olin, 7 Oct: partner sign-in is outside what was approved for this project. If you want it, raise a change request and we will estimate it."], []),
        ("accepted", ["Email from Greta Olin, 8 Oct: understood, not urgent, I will raise it next quarter if it is still needed."], [])]),
    case("one_slip_three_ways", {"Project": "Curlew payroll", "Status": "On track", "Go-live": "2026-12-01"}, [
        ("slip_reported", ["Email from Vik Raman (supplier), 6 Oct: data migration moves from 2 Nov to 23 Nov. Curlew goes live 1 Dec and needs three weeks of parallel running after migration.",
                           "Chat, PM Ada Okoro, 6 Oct: migration slip noted."],
         [MIGRATION]),
        ("restated", ["Meeting notes 7 Oct, Curlew: parallel running cannot start before 23 Nov now, so it would finish 14 Dec.",
                      "Chat, Ada Okoro, 7 Oct: so 1 Dec does not work any more, we need to talk on Friday."],
         [MIGRATION]),
        ("still_open", ["Email Vik Raman, 8 Oct: migration still 23 Nov. Nothing new from our side."], [MIGRATION])]),
    case("tight_but_feasible", {"Project": "Wren warehouse relabel", "Status": "On track", "Deadline": "2026-12-18"}, [
        ("later_delivery", ["Email from Lars Holm (supplier), 6 Oct: the label stock arrives 9 Dec instead of 25 Nov.",
                            "Chat, PM Yara Aziz, 6 Oct: relabelling takes four working days, so we finish 15 Dec. Tighter than I would like, still inside the 18 Dec deadline."], []),
        ("chatter", ["#wren, Yara Aziz, 7 Oct: forklift training is booked for the new starters.",
                     "Ticket WR-8 'Print test labels' Open -> Done."], []),
        ("reconfirmed", ["Email Lars Holm, 8 Oct: label stock confirmed for 9 Dec."], [])]),
]

out = Path(__file__).resolve().parents[1] / "benchmarks/comparison/heldout-v3.json"
out.write_text(json.dumps({"version": 1, "cases": cases}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
print(len(cases), "cases,", sum(len(c["checkpoints"]) for c in cases), "checkpoints,",
      sum(len(cp["expected"]) for c in cases for cp in c["checkpoints"]), "expected catches at checkpoints,",
      len({e["id"] for c in cases for cp in c["checkpoints"] for e in cp["expected"]}), "distinct problems")
