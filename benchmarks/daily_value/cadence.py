"""Calendar schedules and ideal-understanding freshness replay.

The input has explicit state transitions authored in the answer key. This measures
latency caused by scheduling, not either agent's ability to understand source text.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from statistics import median
from zoneinfo import ZoneInfo

UTC = timezone.utc
POLICIES = ("half_hourly", "evening", "evening_morning", "evening_manual")


def instant(value):
    result = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Timestamps must include an offset")
    return result.astimezone(UTC)


def boundaries(start, end, policy, timezone_name, manual=()):
    """Return UTC boundaries. Calendar schedules follow local DST, not UTC +24h."""
    if policy not in POLICIES or end < start:
        raise ValueError("Unsupported policy or inverted window")
    zone = ZoneInfo(timezone_name)
    points = set()
    if policy == "half_hourly":
        at = start.replace(second=0, microsecond=0, minute=start.minute // 30 * 30)
        if at < start:
            at += timedelta(minutes=30)
        while at <= end:
            points.add(at)
            at += timedelta(minutes=30)
    else:
        day = start.astimezone(zone).date()
        last = end.astimezone(zone).date()
        while day <= last:
            if day.weekday() < 5:
                hours = (8, 17) if policy == "evening_morning" else (17,)
                for hour in hours:
                    at = datetime(day.year, day.month, day.day, hour, tzinfo=zone).astimezone(UTC)
                    if start <= at <= end:
                        points.add(at)
            day += timedelta(days=1)
    if policy == "evening_manual":
        points.update(at for at in map(instant, manual) if start <= at <= end)
    return sorted(points)


def apply(state, event):
    operation = event["operation"]
    if operation == "noop":
        return
    key = event["concern"]
    if operation in {"withdraw", "revoke"} and event.get("retired_evidence_ids"):
        retired = set(event["retired_evidence_ids"])
        for finding, row in list(state.items()):
            if retired.intersection(row["evidence_ids"]):
                state.pop(finding)
    elif operation in {"resolve", "withdraw", "revoke"}:
        state.pop(key, None)
    elif operation in {"open", "correct"}:
        state[key] = {"concern": key, "revision": event.get("revision", 1),
                      "evidence_ids": event.get("evidence_ids", [event["id"]])}
    else:
        raise ValueError("Unsupported operation")


def replay_case(case, suite, policy, processing_minutes=5):
    if processing_minutes < 0:
        raise ValueError("Processing delay cannot be negative")
    start, end = instant(suite["start"]), instant(suite["end"])
    ticks = boundaries(start, end, policy, suite["timezone"], suite.get("manual_refreshes", []))
    events = sorted(case["events"], key=lambda e: (instant(e["at"]), e["id"]))
    state = {r["concern"]: dict(r) for r in case.get("initial_state", [])}
    current = {}
    observations = []
    delays, deadline_misses = [], []
    delay = timedelta(minutes=processing_minutes)
    # AI starts with a snapshot at a boundary; events arriving during processing
    # wait for the next boundary. Free permission checks apply at display time.
    for event in events:
        at = instant(event["at"])
        if event.get("free_check"):
            handled = at
        else:
            next_tick = next((t for t in ticks if t >= at), None)
            handled = next_tick + delay if next_tick is not None else None
        if event["operation"] != "noop":
            minutes = (handled - at).total_seconds() / 60 if handled else None
            delays.append({"event": event["id"], "minutes": minutes,
                           "available_at": handled.isoformat() if handled else None})
            if event.get("deadline") and (handled is None or handled > instant(event["deadline"])):
                deadline_misses.append(event["id"])
    for checkpoint in case["checkpoints"]:
        at = instant(checkpoint["at"])
        visible = {k: dict(v) for k, v in state.items()}
        applied = []
        for event in events:
            happened = instant(event["at"])
            if happened > at:
                break
            next_tick = next((t for t in ticks if t >= happened), None)
            available = happened if event.get("free_check") else next_tick + delay if next_tick else None
            if available is not None and available <= at:
                apply(visible, event)
                applied.append(event["id"])
        # A withdrawal after a paid snapshot must still hide its derived content.
        # Reapplying free removals prevents an old in-flight run resurrecting it.
        retired = {eid for event in events if instant(event["at"]) <= at and event.get("free_check")
                   for eid in event.get("retired_evidence_ids", [])}
        visible = {k: r for k, r in visible.items() if not retired.intersection(r["evidence_ids"])}
        current[checkpoint["id"]] = list(visible.values())
        expected = {r["concern"]: r for r in checkpoint["expected"]}
        stale = [k for k, r in visible.items() if k not in expected or
                 r["revision"] != expected[k]["revision"]]
        missing = [k for k, r in expected.items() if k not in visible or
                   visible[k]["revision"] != r["revision"]]
        forbidden = set(checkpoint.get("forbidden_evidence_ids", []))
        leaks = sum(bool(forbidden & set(r["evidence_ids"])) for r in visible.values())
        observations.append({"checkpoint": checkpoint["id"], "missing_or_old": missing,
                             "stale_items": stale, "unauthorized_items": leaks,
                             "expected_items": len(expected), "applied_events": applied})
    values = [r["minutes"] for r in delays if r["minutes"] is not None]
    return {"case": case["id"], "category": case["category"], "event_delays": delays,
            "deadline_misses": deadline_misses, "observations": observations,
            "predictions": current, "median_delay_minutes": median(values) if values else None,
            "max_delay_minutes": max(values) if values else None}


def freshness(suite, processing_minutes=5):
    output = {}
    for policy in POLICIES:
        cases = [replay_case(c, suite, policy, processing_minutes) for c in suite["cases"]]
        observations = [o for c in cases for o in c["observations"]]
        delays = [d["minutes"] for c in cases for d in c["event_delays"] if d["minutes"] is not None]
        expected = sum(o["expected_items"] for o in observations)
        missing = sum(len(o["missing_or_old"]) for o in observations)
        output[policy] = {"cases": cases, "expected_checkpoint_items": expected,
                          "missing_or_old_checkpoint_items": missing,
                          "checkpoint_coverage": (expected - missing) / expected if expected else None,
                          "stale_checkpoint_items": sum(len(o["stale_items"]) for o in observations),
                          "unauthorized_checkpoint_items": sum(o["unauthorized_items"] for o in observations),
                          "deadline_misses": sum(len(c["deadline_misses"]) for c in cases),
                          "median_event_delay_minutes": median(delays) if delays else None,
                          "max_event_delay_minutes": max(delays) if delays else None,
                          "events_not_processed_by_window_end": sum(d["minutes"] is None for c in cases for d in c["event_delays"])}
    return {"kind": "ideal-understanding-cadence-replay", "model_api_calls": 0,
            "processing_minutes": processing_minutes, "policies": output,
            "limitations": ["Structured answer-key transitions assume perfect interpretation; coverage is not model recall.",
                            "The manual policy has preselected user clicks, not an autonomous urgency detector.",
                            "Free source/permission removals are assumed immediate; production sync latency is additional."]}
