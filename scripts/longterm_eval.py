"""Long-term comparison, offline: who still has the evidence in front of them when it matters?

    python scripts/longterm_eval.py --suite benchmarks/longterm/longterm-v1.json --out OUT.json

No model calls. For each storyline in the long-horizon suite (benchmarks/longterm/generate.py) and
each organization size, it works out how many days of raw history each system can read at once,
and whether the evidence a finding needs is still in that view when the finding is due -- or has
aged out, so it can only be caught from memory:

- a generic agent re-reads its history each run, up to its context window (200k, 1M) or a cost
  cap (50k) -- it may also keep notes (assistant adapter, ASSISTANT_CONTEXT_TOKENS);
- Ondatrace's reasoning pass reads the newest sources up to its own limits
  (portfolio_reasoning.MAX_MESSAGES / MAX_EVIDENCE_CHARS) plus its record: tracked insights,
  approved state, history, connections, tasks.

Storylines are "remember" (visible from the start, must stay open as evidence ages: Ondatrace keeps
these as tracked insights) or "connect" (an old, harmless fact matters only with a later event:
needs memory of facts -- the generic agent's free-text notes, Ondatrace's evidence-linked
portfolio_facts). It also projects each system's input and cost per day as history grows. What it can't measure
offline is whether either system's memory (the agent's notes, Ondatrace's record) actually keeps
what aged out -- that needs live runs on the same suite through the comparison harness.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "src"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

CHARS_PER_TOKEN = 4
RUNS_PER_DAY = 20            # every 30 minutes over a 10-hour working day, for both systems
PROMPT_OVERHEAD = 4_000      # instructions, approved state, tracked findings

# Message volume and average message length (tokens) per organization size.
PROFILES = {
    "suite as generated": None,                      # measured from the suite itself
    "small team (60 msgs/day)": (60, 150),
    "design partner, 10 people (300 msgs/day)": (300, 150),
    "50-person org (1,500 msgs/day)": (1500, 150),
}
AGENT_WINDOWS = {"generic agent, 50k cost cap": 50_000, "generic agent, 200k window": 200_000,
                 "generic agent, 1M window": 1_000_000}


def _said_days(suite: dict) -> dict:
    """evidence id -> the day it was first said (first checkpoint day it appears)."""
    said = {}
    for cp in suite["cases"][0]["checkpoints"]:
        day = cp["minute"] // 1440
        for e in cp["evidence"]:
            said.setdefault(e["id"], day)
    return said


def _suite_profile(suite: dict) -> tuple[float, float]:
    last = suite["cases"][0]["checkpoints"][-1]
    days = max(1, last["minute"] // 1440 + 1)
    tokens = sum(len(e["text"]) for e in last["evidence"]) / CHARS_PER_TOKEN + 10 * len(last["evidence"])
    return len(last["evidence"]) / days, tokens / len(last["evidence"])


def windows(volume: float, tokens_per_msg: float) -> dict:
    """Days of raw history each system reads at once, at this volume."""
    from pmo_agents import portfolio_reasoning as pr
    per_day = volume * tokens_per_msg
    out = {name: max(0.0, (budget - PROMPT_OVERHEAD) / per_day) for name, budget in AGENT_WINDOWS.items()}
    ondatrace_msgs = pr.MAX_MESSAGES / volume
    ondatrace_chars = pr.MAX_EVIDENCE_CHARS / (per_day * CHARS_PER_TOKEN)
    out["Ondatrace reasoning window"] = min(ondatrace_msgs, ondatrace_chars)
    return out


def needs(suite: dict) -> list[dict]:
    """Each storyline finding: when it is first due, how old its required evidence is then, how long
    it stays due, and what kind of long-term-memory behavior it exercises.

    Suites may name the memory kind explicitly (connect, accumulate, contradict, remember, revoke,
    supersede, privacy, correct). Older suites remain compatible: when metadata is absent we infer
    the original connect/remember distinction from evidence age.
    """
    said = _said_days(suite)
    due = {}
    for cp in suite["cases"][0]["checkpoints"]:
        day = cp["minute"] // 1440
        for e in cp["expected"]:
            previous = due.get(e["id"])
            if previous is None:
                previous = (day, day, e.get("requires") or [], e["description"], e.get("memory_kind"))
            first, _, req, desc, kind = previous
            due[e["id"]] = (first, day, req, desc, kind or e.get("memory_kind"))
    out = []
    for fid, (first, last, req, desc, kind) in due.items():
        at_first = max((first - said[r] for r in req), default=0)
        oldest = max((last - said[r] for r in req), default=0)
        out.append({"finding": fid, "due_day": first, "last_due_day": last, "requires": req,
                    "kind": kind or ("connect" if at_first > 0 else "remember"),
                    "evidence_age_when_first_due": at_first, "oldest_evidence_age_while_due": oldest,
                    "description": desc})
    return out


def _generic_cost(volume: float, tokens_per_msg: float, history_days: float, budget: int) -> dict:
    """One generic-agent tier at a chosen context budget, using the same caching/output assumptions."""
    from pmo_agents import llm_router
    main_in, main_out, read_mult, _ = llm_router.prices(llm_router.main_model())
    history = volume * tokens_per_msg * history_days
    new_per_run = volume * tokens_per_msg / RUNS_PER_DAY
    tokens = min(history, max(0, budget - PROMPT_OVERHEAD)) + PROMPT_OVERHEAD
    cached = max(0.0, tokens - new_per_run - PROMPT_OVERHEAD)
    per_run = ((tokens - cached) * main_in + cached * main_in * read_mult + 1500 * main_out) / 1e6
    return {"input_tokens_per_run": round(tokens), "usd_per_day": per_run * RUNS_PER_DAY}


def equal_budget_generic(volume: float, tokens_per_msg: float, history_days: float, target_usd: float,
                         max_context: int = 1_000_000) -> dict:
    """Largest generic-agent context that fits inside Ondatrace's modeled daily spend."""
    minimum = _generic_cost(volume, tokens_per_msg, history_days, PROMPT_OVERHEAD)
    if minimum["usd_per_day"] > target_usd:
        return {
            "context_tokens": PROMPT_OVERHEAD,
            "days_of_raw_history_in_view": 0.0,
            "usd_per_day": round(minimum["usd_per_day"], 2),
            "affordable": False,
        }
    low, high = PROMPT_OVERHEAD, max_context
    while low < high:
        mid = (low + high + 1) // 2
        if _generic_cost(volume, tokens_per_msg, history_days, mid)["usd_per_day"] <= target_usd:
            low = mid
        else:
            high = mid - 1
    cost = _generic_cost(volume, tokens_per_msg, history_days, low)
    raw_tokens = max(0, cost["input_tokens_per_run"] - PROMPT_OVERHEAD)
    return {
        "context_tokens": low,
        "days_of_raw_history_in_view": raw_tokens / max(1.0, volume * tokens_per_msg),
        "usd_per_day": round(cost["usd_per_day"], 2),
        "affordable": True,
    }


def cost_per_day(volume: float, tokens_per_msg: float, history_days: float) -> dict:
    """Input tokens per run and $ per day after `history_days` of history, at the main tier's
    prices (llm_router), for each system. The generic agent re-reads min(history, window) each run,
    with prompt caching on the unchanged part (fair to it); Ondatrace sorts each message on the light
    tier and reads its bounded window when something changed."""
    from pmo_agents import llm_router, portfolio_reasoning as pr
    main_in, main_out, read_mult, _ = llm_router.prices(llm_router.main_model())
    light_in, light_out, _, _ = llm_router.prices(llm_router.light_model())
    history = volume * tokens_per_msg * history_days
    new_per_run = volume * tokens_per_msg / RUNS_PER_DAY
    out = {}
    for name, budget in AGENT_WINDOWS.items():
        tokens = min(history, budget - PROMPT_OVERHEAD) + PROMPT_OVERHEAD
        cached = max(0.0, tokens - new_per_run - PROMPT_OVERHEAD)
        per_run = ((tokens - cached) * main_in + cached * main_in * read_mult + 1500 * main_out) / 1e6
        out[name] = {"input_tokens_per_run": round(tokens), "usd_per_day": round(per_run * RUNS_PER_DAY, 2)}
    window = min(pr.MAX_MESSAGES * tokens_per_msg, pr.MAX_EVIDENCE_CHARS / CHARS_PER_TOKEN, history) + 6_000
    reasoning = (window * 0.4 * main_in + window * 0.6 * main_in * read_mult + 1200 * main_out) / 1e6
    sorting = volume * ((tokens_per_msg + 800) * light_in + 80 * light_out) / 1e6
    out["Ondatrace"] = {"input_tokens_per_run": round(window), "usd_per_day": round(reasoning * RUNS_PER_DAY + sorting, 2)}
    return out


def evaluate(suite: dict) -> dict:
    stories = needs(suite)
    result = {"storylines": stories, "profiles": {}}
    for profile, shape in PROFILES.items():
        volume, tpm = shape or _suite_profile(suite)
        view = windows(volume, tpm)
        cost_30 = cost_per_day(volume, tpm, 30)
        cost_90 = cost_per_day(volume, tpm, 90)
        cost_365 = cost_per_day(volume, tpm, 365)
        equal = equal_budget_generic(volume, tpm, 90, cost_90["Ondatrace"]["usd_per_day"])
        result["profiles"][profile] = {
            "messages_per_day": round(volume, 1), "tokens_per_message": round(tpm),
            "days_of_raw_history_in_view": {k: round(v, 1) for k, v in view.items()},
            "in_view_while_due": {s["finding"]: {k: s["oldest_evidence_age_while_due"] <= v for k, v in view.items()}
                                  for s in stories},
            "cost_after_90_days": cost_90,
            "cost_over_time": {"day_30": cost_30, "day_90": cost_90, "day_365": cost_365},
            "equal_budget_generic_after_90_days": equal,
            "equal_budget_in_view_while_due": {
                s["finding"]: (
                    bool(equal["affordable"])
                    and s["oldest_evidence_age_while_due"] <= equal["days_of_raw_history_in_view"]
                )
                for s in stories
            },
        }
    return result


def summary(result: dict) -> str:
    lines = []
    for profile, r in result["profiles"].items():
        lines.append(f"\n== {profile}: {r['messages_per_day']} msgs/day")
        lines.append("  days of raw history in view: " + ", ".join(f"{k} {v}" for k, v in r["days_of_raw_history_in_view"].items()))
        names = list(r["days_of_raw_history_in_view"])
        lines.append("  " + " " * 44 + " | ".join(n.replace("generic agent, ", "agent ").replace("Ondatrace reasoning window", "Ondatrace") for n in names))
        for s in result["storylines"]:
            cells = []
            for name, ok in r["in_view_while_due"][s["finding"]].items():
                if ok:
                    cells.append("in view")
                elif name.startswith("Ondatrace"):
                    memory = {
                        "remember": "tracked-insight memory",
                        "connect": "fact memory",
                        "accumulate": "fact/history memory",
                        "contradict": "approved-state memory",
                        "revoke": "source-lifecycle memory",
                        "supersede": "source-lifecycle memory",
                        "privacy": "permission-aware memory",
                        "correct": "fact correction memory",
                    }.get(s["kind"], "memory")
                    cells.append(memory)
                else:
                    cells.append("its notes")
            lines.append(f"  {s['finding']:30s} {s['kind']:8s} {s['oldest_evidence_age_while_due']:>3}d: " + " | ".join(cells))
        lines.append("  after 90 days: " + "; ".join(f"{k} ${v['usd_per_day']}/day ({v['input_tokens_per_run']:,} tokens/run)"
                                                    for k, v in r["cost_after_90_days"].items()))
        equal = r["equal_budget_generic_after_90_days"]
        if equal["affordable"]:
            lines.append(
                f"  same-budget generic: {equal['context_tokens']:,} tokens, "
                f"{equal['days_of_raw_history_in_view']:.1f} days raw history "
                f"at ${equal['usd_per_day']}/day"
            )
        else:
            lines.append(
                f"  same-budget generic: prompt/output floor alone costs ${equal['usd_per_day']}/day, "
                "above Ondatrace's modeled daily budget"
            )
    return "\n".join(lines)


def main():
    from scripts import comparison_harness as h
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--suite", type=Path, default=ROOT / "benchmarks/longterm/longterm-v1.json")
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    suite, _ = h.load_suite(a.suite)
    result = evaluate(suite)
    a.out.write_text(json.dumps(result, indent=1))
    print(summary(result))


if __name__ == "__main__":
    main()
