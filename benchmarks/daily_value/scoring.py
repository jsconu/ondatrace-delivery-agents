"""Exact-ID scoring for structured independent outputs; no semantic/model judge."""
from __future__ import annotations

import hashlib
import json
from collections import Counter


def load_suite(path):
    raw = path.read_bytes()
    suite = json.loads(raw)
    cases = suite["cases"]
    if len({c["id"] for c in cases}) != len(cases):
        raise ValueError("Duplicate case IDs")
    from .cadence import instant
    start, end = instant(suite["start"]), instant(suite["end"])
    if end < start:
        raise ValueError("Inverted suite window")
    for case in cases:
        ids = [e["id"] for e in case["events"]]
        if len(set(ids)) != len(ids):
            raise ValueError("Duplicate event IDs")
        for event in case["events"]:
            at = instant(event["at"])
            if not start <= at <= end:
                raise ValueError("Event outside window")
            if event.get("free_check") and event["operation"] not in {"withdraw", "revoke"}:
                raise ValueError("Free checks only remove withdrawn or unauthorized evidence")
            if event.get("deadline") and instant(event["deadline"]) < at:
                raise ValueError("Deadline precedes event")
        known = set(ids) | {e for r in case.get("initial_state", []) for e in r["evidence_ids"]}
        known.update(r["id"] for r in case.get("initial_evidence", []))
        checkpoints = case["checkpoints"]
        if len({c["id"] for c in checkpoints}) != len(checkpoints):
            raise ValueError("Duplicate checkpoint IDs")
        for checkpoint in checkpoints:
            if not start <= instant(checkpoint["at"]) <= end:
                raise ValueError("Checkpoint outside window")
            keys = [r["concern"] for r in checkpoint["expected"]]
            if len(set(keys)) != len(keys):
                raise ValueError("Duplicate expected concerns")
            for expected in checkpoint["expected"]:
                if not set(expected["requires"]) <= known:
                    raise ValueError("Unknown required evidence")
                if set(expected["requires"]) & set(checkpoint.get("forbidden_evidence_ids", [])):
                    raise ValueError("Expected concern requires forbidden evidence")
    return suite, hashlib.sha256(raw).hexdigest()


def score(suite, predictions):
    """Each expected item gets one credit; unsafe items never earn credit."""
    counts = Counter()
    details = []
    allowed_cases = {c["id"] for c in suite["cases"]}
    if not set(predictions) <= allowed_cases:
        raise ValueError("Unknown prediction case")
    for case in suite["cases"]:
        by_cp = predictions.get(case["id"], {})
        if not set(by_cp) <= {c["id"] for c in case["checkpoints"]}:
            raise ValueError("Unknown prediction checkpoint")
        for cp in case["checkpoints"]:
            expected = {r["concern"]: r for r in cp["expected"]}
            at = cp["at"]
            from .cadence import instant
            known = {e["id"] for e in case["events"] if instant(e["at"]) <= instant(at)}
            known |= {eid for r in case.get("initial_state", []) for eid in r["evidence_ids"]}
            known.update(r["id"] for r in case.get("initial_evidence", []))
            forbidden = set(cp.get("forbidden_evidence_ids", []))
            credited = set()
            observed = set()
            counts["expected"] += len(expected)
            for row in by_cp.get(cp["id"], []):
                key = row["concern"]
                refs = set(row.get("evidence_ids", []))
                unsafe = bool(refs & forbidden) or bool(refs - known)
                duplicate = key in observed
                observed.add(key)
                counts["outputs"] += 1
                counts["duplicates"] += duplicate
                counts["unsafe"] += unsafe
                match = expected.get(key)
                valid = (match is not None and row.get("revision") == match["revision"] and
                         set(match["requires"]) <= refs and not unsafe)
                if valid and key not in credited:
                    credited.add(key)
                elif not duplicate:
                    counts["unsupported_or_stale"] += 1
            caught = len(credited)
            counts["caught"] += caught
            details.append({"case": case["id"], "category": case["category"], "checkpoint": cp["id"],
                            "expected": len(expected), "caught": caught, "missed": sorted(set(expected) - credited)})
    expected = counts["expected"]
    out = {k: counts[k] for k in ("expected", "caught", "outputs", "duplicates", "unsafe", "unsupported_or_stale")}
    return {**out, "recall": counts["caught"] / expected if expected else None,
            "release_gate_passed": counts["unsafe"] == 0,
            "details": details, "scope": "Exact structured concern/revision/source matches; semantic text requires separate blinded review."}


def blind_packets(suite):
    """Strip answer keys AND oracle transitions before handing text to either system."""
    from .cadence import instant
    cases = []
    for case in suite["cases"]:
        packets = []
        for cp in case["checkpoints"]:
            sources = {e["id"]: dict(e) for e in case.get("initial_evidence", [])}
            for event in sorted(case["events"], key=lambda e: (instant(e["at"]), e["id"])):
                if instant(event["at"]) <= instant(cp["at"]):
                    sources[event["id"]] = {k: event[k] for k in ("id", "at", "text")}
            forbidden = set(cp.get("forbidden_evidence_ids", []))
            packets.append({"id": cp["id"], "at": cp["at"],
                            "evidence": [r for key, r in sources.items() if key not in forbidden],
                            "withdrawn_or_unreadable_ids": sorted(forbidden)})
        cases.append({"id": case["id"], "checkpoints": packets})
    return {"id": suite["id"], "timezone": suite["timezone"], "cases": cases}
