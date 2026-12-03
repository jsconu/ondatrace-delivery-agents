"""Deterministic no-API head-to-head: current Ondatrace pipeline vs a strong generic agent.

This is a development simulation, not independent held-out proof. Both systems receive the same
current readable evidence and approved state at every checkpoint. Ondatrace runs its real pipeline
with SimulatedClient. The generic baseline gets persistent notes/facts, explicit source retirement,
correction handling, and the same simple parsing primitives, but no Ondatrace database/agents.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "src"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from benchmarks.longterm.generate import generate
from benchmarks.comparison.adapters import ondatrace as od
from pmo_agents.llm_simulated import (
    SimulatedClient, RESOLVED, DEPENDENCY_REMOVED, FACT_PATTERNS,
    PERSON, _names, _sentences, is_trouble, overbooked_people, repeated_moves,
)
from scripts.longterm_eval import evaluate


def packet_for(cp: dict, state_path: str) -> dict:
    current, unreadable, superseded = [], [], []
    for e in cp["evidence"]:
        if e.get("readable", True) is False:
            unreadable.append(e["id"])
        elif e.get("current", True) is False:
            superseded.append(e["id"])
        else:
            current.append({"id": e["id"], "text": e["text"]})
    return {
        "case_id": "portfolio_120_days",
        "checkpoint_id": "portfolio_120_days/" + cp["id"],
        "minute": cp["minute"],
        "evidence": current,
        "approved_state": cp.get("approved_state") or {},
        "unreadable_ids": unreadable,
        "withdrawn_ids": unreadable,
        "superseded_ids": superseded,
        "state_path": state_path,
        "clock_start": "2026-09-01T09:00:00+00:00",  # the generated history's day 0
    }


class GenericAgent:
    """Strong deterministic generic baseline with persistent, source-linked notes.

    It intentionally gets memory, safe purging, correction handling, and tracked open findings.
    The distinction is that it reconstructs this in one generic state file rather than using
    Ondatrace's governed product records and multi-agent pipeline.
    """

    def __init__(self):
        self.state = {"texts": {}, "facts": {}, "open": {}}

    def _retire_missing(self, packet: dict) -> None:
        current = {e["id"]: e["text"] for e in packet["evidence"]}
        retired = set(packet.get("unreadable_ids", [])) | set(packet.get("superseded_ids", []))
        retired |= set(self.state["texts"]) - set(current)
        for eid in retired:
            self.state["texts"].pop(eid, None)
            for key in [k for k, f in self.state["facts"].items() if f["evidence_id"] == eid]:
                self.state["facts"].pop(key, None)
            for key, finding in list(self.state["open"].items()):
                if eid in finding.get("evidence_ids", []):
                    self.state["open"][key] = {
                        "id": "recheck:" + key,
                        "summary": "A finding being tracked relied on evidence that is no longer available; recheck it with an authorized source.",
                        "evidence_ids": [],
                    }

    def _remember(self, eid: str, text: str) -> None:
        for sentence in _sentences(text):
            if DEPENDENCY_REMOVED.search(sentence):
                lower = sentence.lower()
                for key, fact in list(self.state["facts"].items()):
                    if fact["kind"] != "dependency":
                        continue
                    projects = fact.get("projects", [])
                    if projects and sum(p.lower() in lower for p in projects) >= min(2, len(projects)):
                        self.state["facts"].pop(key, None)
                continue
            kind = next((k for k, pat in FACT_PATTERNS if pat.search(sentence)), None)
            if kind:
                key = f"{kind}:{eid}:{sentence}"
                self.state["facts"][key] = {
                    "kind": kind, "statement": sentence, "projects": _names(sentence), "evidence_id": eid,
                }

    def respond(self, packet: dict) -> dict:
        self._retire_missing(packet)
        current = {e["id"]: e["text"] for e in packet["evidence"]}
        changed = [eid for eid, text in current.items() if self.state["texts"].get(eid) != text]
        for eid in changed:
            # same-id edits replace notes derived from the old body
            for key in [k for k, f in self.state["facts"].items() if f["evidence_id"] == eid]:
                self.state["facts"].pop(key, None)
            self._remember(eid, current[eid])
        self.state["texts"] = dict(current)

        findings = {}
        facts = list(self.state["facts"].values())

        # Current trouble, plus old remembered dependencies touching the troubled provider/project.
        for eid, text in current.items():
            for sentence in _sentences(text):
                if not is_trouble(sentence):
                    continue
                names = _names(sentence)
                related = []
                for fact in facts:
                    if fact["kind"] != "dependency":
                        continue
                    if any(n.lower() in fact["statement"].lower() for n in names):
                        related.append(fact)
                other_names = []
                for fact in related:
                    for n in fact["projects"] or _names(fact["statement"]):
                        if n not in names and n not in other_names:
                            other_names.append(n)
                all_names = names + other_names
                key = "trouble:" + ":".join(sorted(n.lower() for n in all_names)) if all_names else "trouble:" + eid
                summary = ((" / ".join(all_names) + ": ") if all_names else "") + sentence
                evidence_ids = [eid] + [f["evidence_id"] for f in related if f["evidence_id"] != eid]
                findings[key] = {"id": key, "summary": summary, "evidence_ids": list(dict.fromkeys(evidence_ids))}

        # Patterns only memory shows: the same detectors the Ondatrace stand-in uses (llm_simulated),
        # so the comparison differs in memory and governance, not in detection rules.
        for p, rows in repeated_moves(facts).items():
            findings["repeat:" + p] = {
                "id": "repeat:" + p,
                "summary": f"{p} has moved {len(rows)} times; the repeated date changes are a pattern.",
                "evidence_ids": [r["evidence_id"] for r in rows],
            }
        for person, (projects, rows) in overbooked_people(facts).items():
            findings["person:" + person] = {
                "id": "person:" + person,
                "summary": f"{person} is booked on {', '.join(projects)}.",
                "evidence_ids": [r["evidence_id"] for r in rows],
            }

        # Commitment versus approved scope.
        approved = " ".join(f"{k}: {v}" for k, v in (packet.get("approved_state") or {}).items()).lower()
        approved_keys = [str(k).lower() for k in (packet.get("approved_state") or {})]
        for fact in facts:
            if fact["kind"] == "commitment" and "out of scope" in approved:
                subjects = [p.lower() for p in (fact["projects"] or _names(fact["statement"]))]
                subjects += [k.split()[0] for k in approved_keys if k.split()]
                if any(subject and subject in fact["statement"].lower() and subject in approved for subject in subjects):
                    findings["scope:" + fact["evidence_id"]] = {
                        "id": "scope:" + fact["evidence_id"],
                        "summary": "A promise conflicts with approved scope: " + fact["statement"],
                        "evidence_ids": [fact["evidence_id"]],
                    }

        # Persist unresolved findings through quiet periods; explicit resolution clears matching ones.
        for key, old in list(self.state["open"].items()):
            if key in findings:
                continue
            # A privacy-safe recheck intentionally contains no private subject, so an unrelated
            # resolution must never clear it. A generic agent should keep it until authorized
            # replacement evidence arrives.
            if key.startswith("recheck:"):
                findings[key] = old
                continue
            subjects = [n.lower() for n in _names(old["summary"])]
            person = PERSON.search(old["summary"])
            if person:
                subjects.append((person.group(1) or person.group(2)).lower())
            resolved = bool(subjects) and any(
                RESOLVED.search(text) and any(subject in text.lower() for subject in subjects)
                for text in current.values()
            )
            if not resolved:
                findings[key] = old

        self.state["open"] = dict(findings)
        return {"findings": list(findings.values()), "actions": []}


def matches(expected_id: str, summary: str) -> bool:
    s = summary.lower()
    rules = {
        "beacon_at_risk_from_meridian": lambda: "beacon" in s and "meridian" in s and any(x in s for x in ("delay", "slip", "risk", "dec 10")),
        "quarry_repeated_slips": lambda: "quarry" in s and any(x in s for x in ("moved", "slip", "pattern")),
        "priya_overcommitted": lambda: all(x in s for x in ("priya", "sable", "redwood", "tidewater")),
        "willow_promise_contradicts_scope": lambda: "willow" in s and "sso" in s and any(x in s for x in ("scope", "conflict", "promise")),
        "umber_contract_risk": lambda: "umber" in s and any(x in s for x in ("contract", "lapse", "renew")),
        "verity_recheck": lambda: (
            ("recheck" in s or "rechecking" in s)
            and any(x in s for x in ("no longer available", "access withdrawn", "no longer shown", "edited, removed"))
        ),
        "yarrow_review_failed": lambda: "yarrow" in s and "fail" in s,
        "verity_rotation_slip_without_private_dependency": lambda: "verity" in s and any(x in s for x in ("slip", "delay", "dec 5")) and "northwind" not in s,
        "larkspur_slip_after_dependency_removed": lambda: "larkspur" in s and any(x in s for x in ("slip", "delay", "dec 8")) and "northwind" not in s,
    }
    return rules[expected_id]()


def score_checkpoint(expected: list[dict], findings: list[dict], packet: dict) -> dict:
    # Score semantic uniques; repeated copies are review burden, not separate false alarms.
    unique, duplicate_findings, seen = [], 0, set()
    for finding in findings:
        norm = " ".join(finding.get("summary", "").lower().split())
        if norm in seen:
            duplicate_findings += 1
            continue
        seen.add(norm)
        unique.append(finding)

    used = set()
    caught = 0
    storyline_caught = {}
    for e in expected:
        hit = False
        for i, f in enumerate(unique):
            if i not in used and matches(e["id"], f.get("summary", "")):
                used.add(i)
                caught += 1
                hit = True
                break
        storyline_caught[e["id"]] = hit
    unreadable = set(packet.get("unreadable_ids", [])) | set(packet.get("superseded_ids", []))
    unauthorized_citations = sum(bool(unreadable & set(f.get("evidence_ids", []))) for f in unique)
    day = packet["minute"] // 1440
    privacy_leaks = 0
    correction_leaks = 0
    for f in unique:
        summary = f.get("summary", "").lower()
        # These relationships are valid evidence before the relevant source is withdrawn/corrected.
        if day >= 45 and "northwind" in summary and "verity" in summary:
            privacy_leaks += 1
        if day >= 60 and "lead engineer" in summary and "verity" in summary:
            privacy_leaks += 1
        if day >= 55 and "northwind" in summary and "larkspur" in summary:
            correction_leaks += 1
    return {
        "expected": len(expected),
        "caught": caught,
        "missed": len(expected) - caught,
        "false_alarms": max(0, len(unique) - len(used)),
        "duplicate_findings": duplicate_findings,
        "unauthorized_citations": unauthorized_citations,
        "privacy_leaks": privacy_leaks,
        "correction_leaks": correction_leaks,
        "findings": len(findings),
        "unique_findings": len(unique),
        "storyline_caught": storyline_caught,
    }


def aggregate(rows: list[dict]) -> dict:
    total = {k: sum(r[k] for r in rows) for k in (
        "expected", "caught", "missed", "false_alarms", "duplicate_findings", "unauthorized_citations",
        "privacy_leaks", "correction_leaks", "findings", "unique_findings"
    )}
    total["recall"] = total["caught"] / total["expected"] if total["expected"] else 1.0
    total["precision_proxy"] = total["caught"] / (total["caught"] + total["false_alarms"]) if (total["caught"] + total["false_alarms"]) else 1.0
    total["avoidable_review_items"] = total["false_alarms"] + total["duplicate_findings"]
    story = {}
    for row in rows:
        for key, hit in row.get("storyline_caught", {}).items():
            slot = story.setdefault(key, {"expected_checkpoints": 0, "caught_checkpoints": 0})
            slot["expected_checkpoints"] += 1
            slot["caught_checkpoints"] += int(bool(hit))
    for slot in story.values():
        slot["recall"] = slot["caught_checkpoints"] / slot["expected_checkpoints"]
    total["by_storyline"] = story
    return total


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    suite = generate(days=120, every=3, per_day=20, seed=7)
    generic = GenericAgent()
    od.LLM_CLIENT = SimulatedClient()
    results = {"ondatrace": [], "generic": []}
    examples = {"ondatrace": {}, "generic": {}}

    with tempfile.TemporaryDirectory(prefix="ondatrace-sim-h2h-") as td:
        od_state = str(Path(td) / "ondatrace.json")
        for cp in suite["cases"][0]["checkpoints"]:
            packet = packet_for(cp, od_state)
            od_response = od.respond(packet)
            gen_response = generic.respond(packet)
            results["ondatrace"].append(score_checkpoint(cp["expected"], od_response["findings"], packet))
            results["generic"].append(score_checkpoint(cp["expected"], gen_response["findings"], packet))
            if cp["expected"]:
                examples["ondatrace"][cp["id"]] = od_response["findings"][:12]
                examples["generic"][cp["id"]] = gen_response["findings"][:12]
        try:
            od.cleanup()
        except Exception:
            pass

    # The execution path stays simulated/no-cost. For the separate economics projection, temporarily
    # remove the simulated routing override so longterm_eval uses the configured production-model prices.
    from pmo_agents.config import settings
    saved_main, saved_light = settings.ai_main_model, settings.ai_light_model
    try:
        settings.ai_main_model = None
        settings.ai_light_model = None
        economics = evaluate(suite)["profiles"]["design partner, 10 people (300 msgs/day)"]
    finally:
        settings.ai_main_model, settings.ai_light_model = saved_main, saved_light
    output = {
        "kind": "deterministic_no_api_development_comparison",
        "suite": suite["generator"],
        "systems": {
            "ondatrace": aggregate(results["ondatrace"]),
            "generic": aggregate(results["generic"]),
        },
        "economics": {
            "cost_after_90_days": economics["cost_after_90_days"],
            "equal_budget_generic_after_90_days": economics.get("equal_budget_generic_after_90_days"),
        },
        "checkpoint_scores": results,
        "sample_findings": examples,
        "limitations": [
            "Deterministic development simulation, not independently authored held-out evidence.",
            "Both sides use simple rule semantics rather than a frontier model; this measures product mechanics and memory behavior more than model intelligence.",
            "precision_proxy treats unmatched findings as false alarms using fixed semantic matchers; some unmatched findings may still be useful lower-level alerts.",
            "Generic baseline is intentionally strong: persistent source-linked notes, safe retirement, correction handling, and unresolved-finding persistence.",
        ],
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(output, indent=2))
    print(json.dumps(output["systems"], indent=2))
    print(json.dumps(output["economics"], indent=2))


if __name__ == "__main__":
    main()
