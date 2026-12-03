"""Explicit workload projection; scheduling never removes message-processing work.

All dollar outputs are estimates. Token counts can be replayed from a recorded trace
or generated from the labeled synthetic profiles. No vendor SDK or HTTP calls.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .cadence import POLICIES, boundaries, instant


def token_cost(input_tokens, output_tokens, price, *, cached=0, written=0, batch=False):
    values = (input_tokens, output_tokens, cached, written)
    if any(not math.isfinite(v) or v < 0 for v in values) or cached + written > input_tokens:
        raise ValueError("Invalid token counts")
    regular = input_tokens - cached - written
    total = (price["input"] * (regular + cached * price["cache_read_multiplier"] +
                             written * price["cache_write_multiplier"]) +
             price["output"] * output_tokens) / 1_000_000
    return total * (0.5 if batch else 1)


def synthetic_trace(config, profile):
    zone = ZoneInfo(config["timezone"])
    start, end = instant(config["start"]), instant(config["end"])
    day = start.astimezone(zone).date()
    rows = []
    while day <= end.astimezone(zone).date():
        if day.weekday() < 5:
            count = profile["messages_per_workday"]
            for i in range(count):
                # 10% overnight, 15% after 17:00, 75% during the working day.
                fraction = (i + 0.5) / count
                hour = (2 + fraction * 10 if fraction < .1 else
                        17 + (fraction - .1) * 10 if fraction < .25 else
                        8 + (fraction - .25) * 12)
                at = datetime(day.year, day.month, day.day, tzinfo=zone) + timedelta(hours=hour)
                if start <= at.astimezone(start.tzinfo) <= end:
                    rows.append({"at": at.isoformat(), "input_tokens": profile["tokens_per_message"],
                                 "classification_output_tokens": config["classification_output_tokens"]})
        day += timedelta(days=1)
    return rows


def validate_trace(trace):
    for row in trace:
        instant(row["at"])
        for key in ("input_tokens", "classification_output_tokens"):
            value = row[key]
            if type(value) is not int or value < 0:
                raise ValueError("Trace tokens must be nonnegative integers")


def project(config, profile, main_model, policy, *, trace=None, batch=False, cached=True):
    validate_config(config, profile)
    recorded = trace is not None
    trace = synthetic_trace(config, profile) if trace is None else trace
    validate_trace(trace)
    start, end = instant(config["start"]), instant(config["end"])
    if any(not start <= instant(r["at"]) <= end for r in trace):
        raise ValueError("Trace records must lie inside the reporting window")
    ticks = boundaries(start, end, policy, config["timezone"], config.get("manual_refreshes", []))
    rows = sorted(trace, key=lambda r: instant(r["at"]))
    main, light = config["models"][main_model], config["models"][config["light_model"]]
    prefix = config["instructions_tokens"] + config["memory_tokens"]
    capacity = config["new_tokens_per_call"]
    audiences = profile["reasoning_audiences"]
    reasoning, paid_calls, changed_runs, input_total, output_total = 0., 0, 0, 0, 0
    classified, classification = len(rows), 0.
    for row in rows:
        classification += token_cost(row["input_tokens"] + config["classification_prompt_tokens"],
                                     row["classification_output_tokens"], light)
    previous_call, pos = None, 0
    for tick in ticks:
        tokens = 0
        count = 0
        while pos < len(rows) and instant(rows[pos]["at"]) <= tick:
            tokens += rows[pos]["input_tokens"]
            count += 1
            pos += 1
        if not count:
            continue  # unchanged input never incurs a model call
        changed_runs += 1
        chunks = max(1, math.ceil(tokens / capacity))
        for chunk in range(chunks):
            new = min(capacity, max(0, tokens - chunk * capacity))
            out = config["reasoning_output_tokens"] + math.ceil(new * config["output_per_new_token"])
            hit = cached and previous_call is not None and (tick - previous_call).total_seconds() <= config["cache_ttl_seconds"]
            cost = token_cost(prefix + new, out, main, cached=prefix if hit else 0,
                              written=prefix if cached and not hit else 0, batch=batch)
            reasoning += cost * audiences
            paid_calls += audiences
            input_total += (prefix + new) * audiences
            output_total += out * audiences
            previous_call = tick
    # Unprocessed tails are retained and separately priced for an eventual catch-up;
    # they cannot be silently omitted to make evening policies look cheaper.
    tail_tokens = sum(r["input_tokens"] for r in rows[pos:])
    tail_chunks = math.ceil(tail_tokens / capacity)
    deferred_estimate = sum(token_cost(prefix + min(capacity, tail_tokens - i * capacity),
                                      config["reasoning_output_tokens"] + math.ceil(min(capacity, tail_tokens - i * capacity) * config["output_per_new_token"]),
                                      main, batch=batch) * audiences for i in range(tail_chunks))
    zone = ZoneInfo(config["timezone"])
    day, last = start.astimezone(zone).date(), end.astimezone(zone).date()
    workdays = 0
    while day <= last:
        workdays += day.weekday() < 5
        day += timedelta(days=1)
    meeting_calls = workdays * profile["meetings_per_workday"]
    cycle_calls = workdays * (profile["project_cycle_calls_per_day"] + config["other_org_calls_per_day"])
    other = (meeting_calls * token_cost(config["meeting_input_tokens"], config["meeting_output_tokens"], main) +
             cycle_calls * token_cost(config["cycle_input_tokens"], config["cycle_output_tokens"], main))
    retries = config["retry_fraction"] * (reasoning + classification + other + deferred_estimate)
    total = reasoning + classification + other + deferred_estimate + retries
    pricing = profile["license"]
    overage = max(0, total - pricing["included_ai_usd"])
    revenue = pricing["monthly_usd"] + overage * pricing["overage_multiplier"]
    non_ai = pricing["infrastructure_usd"] + pricing["support_usd"]
    contribution = revenue - total - non_ai
    target_margin = config.get("target_contribution_margin", .7)
    return {"model": main_model, "policy": policy, "batch_reasoning": batch, "cache_assumption": cached,
            "messages_classified": classified, "scheduled_opportunities": len(ticks), "changed_reasoning_runs": changed_runs,
            "reasoning_calls": paid_calls, "reasoning_input_tokens": input_total, "reasoning_output_tokens": output_total,
            "classification_calls": classified, "meeting_calls": meeting_calls, "cycle_calls": cycle_calls,
            "deferred_messages": len(rows) - pos, "deferred_reasoning_calls": tail_chunks * audiences,
            "cost_usd": {"reasoning": round(reasoning, 6), "classification": round(classification, 6),
                         "other_ai": round(other, 6), "deferred_catchup": round(deferred_estimate, 6),
                         "retry_allowance": round(retries, 6), "total": round(total, 6)},
            "license_scenario": {"base_revenue_usd": pricing["monthly_usd"], "included_ai_usd": pricing["included_ai_usd"],
                                 "overage_revenue_usd": round(overage * pricing["overage_multiplier"], 2),
                                 "non_ai_cost_usd": non_ai, "contribution_usd": round(contribution, 2),
                                 "contribution_margin": contribution / revenue if revenue else None,
                                 "target_contribution_margin": target_margin,
                                 "base_license_needed_for_target_margin_usd": round(max(0, (total + non_ai) / (1 - target_margin) - overage * pricing["overage_multiplier"]), 2)},
            "trace_kind": "operator-supplied recorded token trace" if recorded else "synthetic workload"}


def validate_config(config, profile):
    instant(config["start"])
    instant(config["end"])
    if instant(config["end"]) < instant(config["start"]):
        raise ValueError("Inverted reporting window")
    for key in ("new_tokens_per_call", "cache_ttl_seconds"):
        if type(config[key]) is not int or config[key] <= 0:
            raise ValueError("Capacity and cache TTL must be positive integers")
    for key in ("instructions_tokens", "memory_tokens", "reasoning_output_tokens", "classification_prompt_tokens",
                "classification_output_tokens", "meeting_input_tokens", "meeting_output_tokens", "cycle_input_tokens",
                "cycle_output_tokens", "other_org_calls_per_day"):
        if type(config[key]) is not int or config[key] < 0:
            raise ValueError("Token/call assumptions must be nonnegative integers")
    for key in ("messages_per_workday", "tokens_per_message", "meetings_per_workday", "project_cycle_calls_per_day"):
        if type(profile[key]) is not int or profile[key] < 0:
            raise ValueError("Workload assumptions must be nonnegative integers")
    if any(not math.isfinite(v) or v < 0 for v in profile["license"].values()):
        raise ValueError("License assumptions must be finite and nonnegative")
    for key in ("reasoning_audiences",):
        if type(profile[key]) is not int or profile[key] < 1:
            raise ValueError("Audience count must be positive")
    if not 0 <= config["retry_fraction"] <= 1 or config["output_per_new_token"] < 0:
        raise ValueError("Invalid retry/output assumptions")
    if not 0 <= config.get("target_contribution_margin", .7) < 1:
        raise ValueError("Contribution margin must be in [0,1)")
    for model in config["models"].values():
        if any(not math.isfinite(v) or v < 0 for v in model.values()):
            raise ValueError("Invalid model prices")


def evaluate(config, recorded_trace=None):
    result = {}
    for name, profile in config["profiles"].items():
        items = []
        for model in config["main_models"]:
            for policy in POLICIES:
                for cache in (False, True):
                    for batch in ((False, True) if policy != "half_hourly" else (False,)):
                        items.append(project(config, profile, model, policy, trace=recorded_trace, batch=batch, cached=cache))
        result[name] = items
    return {"kind": "projected-cadence-economics", "model_api_calls": 0, "profiles": result,
            "assumptions": config, "limitations": [
                "Synthetic tokens are hypotheses, not vendor billing or measured real-model performance.",
                "All message classification, meeting extraction and project-cycle work remains billable under every cadence.",
                "Every audience is assumed to receive all message tokens; multiply only by authorized audience partitions, not users.",
                "A batch discount applies only to reasoning; its completion delay is excluded from dollar estimates.",
                "Cache reuse is an explicit idealized TTL assumption; actual provider hit rates must be measured.",
                "Licenses, support costs and overage multipliers are scenarios, not recommended sale prices.",
                "Changing providers does not establish tokenizer equivalence or a quality advantage."]}
