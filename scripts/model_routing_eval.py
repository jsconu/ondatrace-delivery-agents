"""Which models should do which work? Cost offline; quality when live calls are allowed.

    python scripts/model_routing_eval.py project [--suite S.json ...] [--profile P.json] --out OUT.json
        OFFLINE, no model calls: replays the comparison suites through Ondatrace's real pipeline
        (benchmarks/comparison/adapters/ondatrace.py, local database) with a recording stand-in
        model, measures every request's size by tier (light: message sorting; main: everything
        else), then prices each routing option per run and per month for a workload profile.
        The stand-in's answers are minimal (it flags every message as work on one project and
        reports nothing), so this measures what Ondatrace SENDS, not how well any model judges.

    python scripts/model_routing_eval.py reprice --from EARLIER.json --out OUT.json
        OFFLINE, no replay: prices an earlier project result's measured request sizes for the
        current OPTIONS and prices (new models or routes without rerunning the pipeline).

    python scripts/model_routing_eval.py sorting --model openai:gpt-6-luna --out OUT.json
        LIVE (paid calls): the light tier's real job on benchmarks/routing/sorting-v1.json --
        accuracy, precision/recall on "is this project work", project-name accuracy, tokens,
        cost, and dollars per correctly sorted message. Not run while live calls are paused.

Quality of the main tier is the comparison harness's job: run the Ondatrace adapter with
AI_MAIN_MODEL / AI_LIGHT_MODEL set per routing option (one label each), judge blind, and compare
cost_per_catch (comparison_blind.py's summary) -- dollars per correctly caught finding.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "src"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from pmo_agents.llm_client import LLMTurnResult, ToolCall  # noqa: E402

CHARS_PER_TOKEN = 4  # a planning estimate; real counts come from live runs

# What each option routes where: sorting goes to "light", everything else to "main", unless the option
# names a kind itself (as AI_STAGE_MODELS does per stage). Prices come from settings.llm_model_prices.
OPTIONS = {
    "all-sonnet (before the cost fixes)": {"light": "anthropic:claude-sonnet-5", "main": "anthropic:claude-sonnet-5"},
    "haiku + sonnet (current)": {"light": "anthropic:claude-haiku-4-5-20251001", "main": "anthropic:claude-sonnet-5"},
    "luna + sonnet": {"light": "openai:gpt-6-luna", "main": "anthropic:claude-sonnet-5"},
    "luna + sol": {"light": "openai:gpt-6-luna", "main": "openai:gpt-6.1-sol"},
    "luna + opus (all main work)": {"light": "openai:gpt-6-luna", "main": "anthropic:claude-opus-5-5"},
    "luna + sonnet, opus for reasoning": {"light": "openai:gpt-6-luna", "main": "anthropic:claude-sonnet-5",
                                          "reasoning": "anthropic:claude-opus-5-5"},
}

# Output tokens per call, by kind of work: the stand-in's answers are empty, so real answers are
# assumed at these sizes (adjust with --profile).
DEFAULT_PROFILE = {
    "output_tokens": {"sorting": 80, "reading": 400, "reasoning": 1200, "other": 300},
    # A 10-person design partner, per working day (the BACKLOG cost estimate's assumptions).
    "per_day": {"sorting": 300, "reading": 40, "reasoning": 60, "other": 20},
    "working_days_per_month": 22,
    # Share of a reasoning request's cacheable part that is read from the cache rather than written.
    "cache_hit_rate": 0.6,
    # Input tokens per call where the test scenarios are far smaller than a real organization's
    # (a portfolio-sized reasoning request: all current evidence, tasks, history). Kinds not listed
    # use the measured average; the measured cacheable share is kept.
    "input_tokens": {"reasoning": 20000, "sorting": 1300},
}


def _kind(tools: list[dict], light: bool) -> str:
    names = {t.get("name") for t in tools or []}
    if light or "flag_project_signal" in names:
        return "sorting"
    if "report_insights" in names:
        return "reasoning"
    if names & {"flag_risk", "flag_issue", "propose_task", "suggest_task_update"}:
        return "reading"
    return "other"


def _size(system, messages, tools) -> tuple[int, int]:
    """(tokens, cacheable tokens). Only a request that marks blocks for caching (portfolio reasoning)
    is cacheable: its system prompt and tools, and everything up to the last cache_control mark."""
    total = len(json.dumps({"system": system, "tools": tools}, default=str))
    cacheable, marked = total, False
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            for block in content:
                total += len(json.dumps(block, default=str))
                if "cache_control" in block:
                    cacheable, marked = total, True
        else:
            total += len(json.dumps(content, default=str))
    return total // CHARS_PER_TOKEN, (cacheable if marked else 0) // CHARS_PER_TOKEN


class Recorder:
    """A stand-in model that records each request by kind and gives the smallest valid answer."""

    def __init__(self, calls=None, light=False):
        self.calls = calls if calls is not None else []
        self._light = light

    def with_model(self, model: str):
        from pmo_agents.llm_router import light_model, spec
        return Recorder(self.calls, light=spec(model) == light_model())

    def send(self, system, messages, tools):
        kind = _kind(tools, self._light)
        tokens, cacheable = _size(system, messages, tools)
        self.calls.append({"kind": kind, "input_tokens": tokens, "cacheable_tokens": cacheable})
        names = {t.get("name") for t in tools or []}
        if "flag_project_signal" in names:
            call = ToolCall(id="s", name="flag_project_signal", input={"suggested_name": "Programme", "rationale": "Work."})
            return LLMTurnResult(text="", tool_calls=[call], stop_reason="tool_use", raw_content=[])
        if "report_insights" in names:
            call = ToolCall(id="r", name="report_insights", input={"insights": []})
            return LLMTurnResult(text="", tool_calls=[call], stop_reason="tool_use", raw_content=[])
        return LLMTurnResult(text="Done.", tool_calls=[], stop_reason="end_turn", raw_content=[])


def _adapter():
    spec = importlib.util.spec_from_file_location("ondatrace_adapter", ROOT / "benchmarks/comparison/adapters/ondatrace.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def replay(suite_paths: list[str], connect=None) -> list[dict]:
    """Every request Ondatrace's pipeline makes over the suites' checkpoints, by kind."""
    from scripts import comparison_harness as h
    adapter = _adapter()
    recorder = Recorder()
    adapter.LLM_CLIENT = recorder
    if connect is not None:
        adapter.CONNECT = connect
    with tempfile.TemporaryDirectory() as state_dir:
        for path in suite_paths:
            suite, _ = h.load_suite(path)
            for packet in h.packets(suite):
                packet["state_path"] = str(Path(state_dir) / f"{Path(path).stem}-{packet['case_id']}.json")
                adapter.respond(packet)
    if connect is None:
        adapter.cleanup()
    return recorder.calls


def project(calls: list[dict], profile: dict) -> dict:
    """Measured request sizes priced per routing option: per replayed run and per month."""
    kinds = {}
    for c in calls:
        k = kinds.setdefault(c["kind"], {"calls": 0, "input_tokens": 0, "cacheable_tokens": 0})
        k["calls"] += 1
        k["input_tokens"] += c["input_tokens"]
        k["cacheable_tokens"] += c["cacheable_tokens"]
    averages = {k: {"calls": v["calls"], "avg_input_tokens": round(v["input_tokens"] / v["calls"]),
                    "avg_cacheable_tokens": round(v["cacheable_tokens"] / v["calls"])} for k, v in kinds.items()}
    return price(averages, profile)


def price(averages: dict, profile: dict) -> dict:
    """Per-kind average request sizes priced per routing option (no replay, no model calls)."""
    from pmo_agents.llm_router import prices

    def call_cost(kind: str, model: str, real_size: bool = False) -> float:
        price_in, price_out, read_mult, write_mult = prices(model)
        a = averages.get(kind) or {"avg_input_tokens": 0, "avg_cacheable_tokens": 0}
        if real_size and kind in profile["input_tokens"]:
            share = a["avg_cacheable_tokens"] / a["avg_input_tokens"] if a["avg_input_tokens"] else 0
            size = profile["input_tokens"][kind]
            a = {"avg_input_tokens": size, "avg_cacheable_tokens": round(size * share)}
        fresh = a["avg_input_tokens"] - a["avg_cacheable_tokens"]
        hit = profile["cache_hit_rate"]
        cached_in = a["avg_cacheable_tokens"] * (hit * read_mult + (1 - hit) * write_mult)
        return ((fresh + cached_in) * price_in + profile["output_tokens"].get(kind, 300) * price_out) / 1_000_000

    out = {"measured": averages, "assumptions": profile, "options": {}}
    for name, route in OPTIONS.items():
        model_for = lambda kind: route.get(kind) or (route["light"] if kind == "sorting" else route["main"])  # noqa: E731
        replay_cost = sum(call_cost(k, model_for(k)) * v["calls"] for k, v in averages.items())
        per_day = {k: call_cost(k, model_for(k), real_size=True) * n for k, n in profile["per_day"].items()}
        monthly = sum(per_day.values()) * profile["working_days_per_month"]
        out["options"][name] = {"replay_usd": round(replay_cost, 4), "month_usd": round(monthly, 2),
                                "month_by_kind_usd": {k: round(v * profile["working_days_per_month"], 2) for k, v in per_day.items()}}
    return out


# --- live: the light tier on labelled messages ----------------------------------------------------

def _name_matches(answer: str | None, item: dict) -> bool:
    if not answer or not item.get("project"):
        return False
    wanted = {n.strip().lower() for n in [item["project"], *item.get("accept_also", [])]}
    a = answer.strip().lower()
    return a in wanted or a.removeprefix("project ").strip() in {w.removeprefix("project ").strip() for w in wanted}


def score_sorting(items: list[dict], answers: dict) -> dict:
    """answers: id -> {"flagged": bool, "name": str|None}. Counts and rates for a human to read."""
    tp = sum(1 for i in items if i["is_project_work"] and answers[i["id"]]["flagged"])
    fp = sum(1 for i in items if not i["is_project_work"] and answers[i["id"]]["flagged"])
    fn = sum(1 for i in items if i["is_project_work"] and not answers[i["id"]]["flagged"])
    correct = sum(1 for i in items if (answers[i["id"]]["flagged"] == i["is_project_work"]) and
                  (not i["is_project_work"] or _name_matches(answers[i["id"]]["name"], i)))
    hard = [i for i in items if i.get("difficulty") == "hard"]
    return {"messages": len(items), "correct": correct, "accuracy": round(correct / len(items), 4),
            "precision": round(tp / (tp + fp), 4) if tp + fp else None,
            "recall": round(tp / (tp + fn), 4) if tp + fn else None,
            "hard_accuracy": round(sum(1 for i in hard if (answers[i["id"]]["flagged"] == i["is_project_work"]) and
                                       (not i["is_project_work"] or _name_matches(answers[i["id"]]["name"], i)))
                                   / len(hard), 4) if hard else None,
            "wrong": [i["id"] for i in items if not ((answers[i["id"]]["flagged"] == i["is_project_work"]) and
                                                     (not i["is_project_work"] or _name_matches(answers[i["id"]]["name"], i)))]}


def run_sorting(model: str, dataset: Path, client=None) -> dict:
    """The light tier's real prompt and tool, one call per message, through the router."""
    from pmo_agents.agent_contract import apply_agent_contract
    from pmo_agents.llm_client import CountingLLMClient, for_model
    from pmo_agents.llm_router import default_client
    from pmo_agents.llm_usage import estimated_cost_usd
    from pmo_agents.project_signal_agent import tools
    from pmo_agents.project_signal_agent.agent import SYSTEM_PROMPT
    items = json.loads(dataset.read_text())["messages"]
    meter = CountingLLMClient(for_model(client or default_client(), model))
    answers = {}
    for item in items:
        prompt = f"Source: {item['source']}\nAuthor: {item.get('author') or 'unknown'}\nMessage:\n{item['text']}"
        result = meter.send(apply_agent_contract(SYSTEM_PROMPT), [{"role": "user", "content": prompt}], tools.TOOL_DEFINITIONS)
        flag = next((c for c in result.tool_calls if c.name == "flag_project_signal"), None)
        answers[item["id"]] = {"flagged": flag is not None, "name": (flag.input.get("suggested_name") if flag else None)}
    scored = score_sorting(items, answers)
    cost = estimated_cost_usd(meter.input_tokens, meter.output_tokens)
    return {"model": model, **scored, "usage": meter.usage, "cost_usd": round(cost, 4),
            "usd_per_correct": round(cost / scored["correct"], 6) if scored["correct"] else None}


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("mode", choices=["project", "reprice", "sorting"])
    p.add_argument("--suite", action="append")
    p.add_argument("--profile", type=Path)
    p.add_argument("--model")
    p.add_argument("--from", dest="source", type=Path, help="reprice: an earlier project result")
    p.add_argument("--dataset", type=Path, default=ROOT / "benchmarks/routing/sorting-v1.json")
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    if a.mode == "reprice":
        if not a.source:
            p.error("reprice needs --from")
        earlier = json.loads(a.source.read_text())
        profile = {**earlier["assumptions"], **(json.loads(a.profile.read_text()) if a.profile else {})}
        result = {**price(earlier["measured"], profile), "suites": earlier.get("suites"), "repriced_from": a.source.as_posix()}
    elif a.mode == "project":
        suites = a.suite or [str(ROOT / "benchmarks/comparison/v1.json"), str(ROOT / "benchmarks/comparison/heldout-v1.json")]
        profile = {**DEFAULT_PROFILE, **(json.loads(a.profile.read_text()) if a.profile else {})}
        result = project(replay(suites), profile)
        result["suites"] = suites
    else:
        if not a.model:
            p.error("sorting needs --model")
        result = run_sorting(a.model, a.dataset)
    a.out.write_text(json.dumps(result, indent=1))
    print(json.dumps(result.get("options", result), indent=1))


if __name__ == "__main__":
    main()
