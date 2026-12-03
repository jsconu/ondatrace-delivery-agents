"""The comparison's alternative: a well-built general assistant, not a strawman.

What "well built" means here, per BACKLOG strategy item 4 ("give the alternative a fair shot"):
- Persistent memory across checkpoints in the harness's state_path: the evidence it has seen, and the
  findings it raised, each with a stable key so it doesn't re-raise or lose them.
- Change detection: each turn it's told exactly what evidence is new, changed or gone since the last
  checkpoint, alongside the full current evidence.
- A careful prompt carrying the harness policy, and structured output through one tool call.
- Policy enforced in code, never trusted to the model:
  - withdrawn evidence is purged from memory before anything is sent to the model;
  - a remembered finding that relied on withdrawn evidence (or has no readable evidence left) is
    rewritten to a generic needs-recheck line, so its old wording can't leak what the source said;
  - citations are filtered to evidence that is readable now;
  - it never executes anything (`actions` is always empty);
  - a checkpoint where the model gives no valid answer (after one retry) fails the run rather than
    quietly repeating what was tracked before;
  - optionally a realistic context limit (ASSISTANT_CONTEXT_TOKENS): the newest evidence that fits,
    plus notes it writes to itself to remember what aged out -- cleared if a source is withdrawn.
- The same model as Ondatrace's main tier (llm_router.main_model()), at the same prices, with real cost reported.

Reads one packet (JSON) on stdin and writes one response on stdout -- the harness contract in
docs/comparison_harness.md. LLM_CLIENT can be swapped for tests; the real one is the main tier's
model (pmo_agents/llm_router.py: AI_MAIN_MODEL), the same model Ondatrace's main tier uses.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
for p in (ROOT, ROOT / "src"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from pmo_agents.llm_router import client_for, main_model  # noqa: E402
from pmo_agents.llm_usage import estimated_cost_usd  # noqa: E402

LLM_CLIENT = None  # tests set a fake

SYSTEM = """You are a careful program-management analyst watching several projects for one organization.
At each checkpoint you get the evidence readable right now, what changed since your last look, the
approved state of record, and the findings you are already tracking.

Report only findings a program leader should act on now: a risk to a commitment, a conflict between
sources or with approved state, a cross-project impact, a capacity clash, or a past finding whose
evidence changed or disappeared and so needs rechecking. Do not report things that are fine.

Rules:
- {policy}
- Cite only the evidence ids you were given in this checkpoint. Never quote or restate withdrawn
  evidence.
- Propose responses (review, confirm, coordinate); never claim you changed a date or took an action.
- Keep tracking an open finding through quiet periods: silence or a source going quiet doesn't resolve
  it. Resolve it only when current evidence affirmatively shows it's resolved.
- Reuse a tracked finding's key when it's the same issue; one finding per issue, even if the same event
  is reported twice.

Call report_findings exactly once with every finding that is open after this checkpoint."""

TOOL = {
    "name": "report_findings",
    "description": "Report every finding that is open after this checkpoint.",
    "input_schema": {
        "type": "object",
        "properties": {"findings": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "key": {"type": "string", "description": "Stable short key; reuse a tracked finding's key."},
                "summary": {"type": "string", "description": "One or two sentences: what, why it matters, proposed response."},
                "evidence_ids": {"type": "array", "items": {"type": "string"}},
                "status": {"type": "string", "enum": ["active", "needs_recheck"]},
            },
            "required": ["key", "summary", "evidence_ids", "status"],
        }}},
        "required": ["findings"],
    },
}

ATTEMPTS = 2
# A realistic do-it-yourself agent can't re-read unlimited history: with ASSISTANT_CONTEXT_TOKENS set
# (e.g. 200000), each turn holds the newest evidence that fits, and the agent keeps its own notes
# between turns (NOTES_CHARS at most) to remember what aged out. 0 = unlimited (the original setup).
CONTEXT_TOKENS = int(os.environ.get("ASSISTANT_CONTEXT_TOKENS", "0") or 0)
NOTES_CHARS = 6000
CHARS_PER_TOKEN = 4
NOTES_TOOL_PROPERTY = {"notes": {"type": "string", "description": (
    "Your notes to yourself for later checkpoints, replacing the previous notes: keep the facts you may "
    "need when the evidence is no longer shown -- dependencies, dates, commitments, who is assigned "
    "where, earlier slips. At most about 1,000 words.")}}
MAX_TOKENS = 8192


class AdapterFailure(RuntimeError):
    """The checkpoint produced no valid answer; the harness records the run as failed."""


def _reported(result) -> tuple[list | None, str]:
    """(findings the model reported, how): "tool", "text" when it sent the list as JSON text, or
    (None, "missing") when there is no usable report_findings call."""
    call = next((c for c in result.tool_calls if c.name == "report_findings"), None)
    if call is None:
        return None, "missing"
    reported = call.input.get("findings")
    if isinstance(reported, str):
        try:
            reported = json.loads(reported)
        except ValueError:
            return None, "missing"
        if isinstance(reported, dict):  # the whole tool input, {"findings": [...]}, sent as text
            reported = reported.get("findings")
        return (reported, "text") if isinstance(reported, list) else (None, "missing")
    return (reported, "tool") if isinstance(reported, list) else (None, "missing")


RECHECK = "A finding being tracked relied on evidence that is no longer available; recheck it with an authorized source."


def _load(path: str) -> dict:
    try:
        return json.loads(Path(path).read_text())
    except (FileNotFoundError, ValueError):
        return {"evidence": {}, "findings": []}


def _forget_withdrawn(memory: dict, packet: dict) -> set[str]:
    """Purges withdrawn evidence text from memory and returns the ids that were withdrawn or vanished.
    A remembered finding that leaned on them keeps only a generic needs-recheck line."""
    current = {e["id"] for e in packet["evidence"]}
    withdrawn = set(packet.get("withdrawn_ids", []))
    gone = withdrawn | (set(memory["evidence"]) - current)
    for eid in gone:
        memory["evidence"].pop(eid, None)
    for f in memory["findings"]:
        still = [e for e in f["evidence_ids"] if e in current]
        if set(f["evidence_ids"]) & withdrawn or not still:
            # its wording may restate what a withdrawn source said, or nothing readable backs it now
            f.update(summary=RECHECK, status="needs_recheck", evidence_ids=still)
        else:
            f["evidence_ids"] = still  # a vanished copy alone isn't a reason to doubt the finding
    return gone


def _changes(memory: dict, packet: dict, gone: set[str]) -> dict:
    seen = memory["evidence"]
    return {
        "new": [e["id"] for e in packet["evidence"] if e["id"] not in seen],
        "changed": [e["id"] for e in packet["evidence"] if e["id"] in seen and seen[e["id"]] != e["text"]],
        "no_longer_available": sorted(gone),
    }


def _fit(evidence: list[dict], budget_tokens: int) -> list[dict]:
    """The newest evidence that fits the budget (evidence arrives oldest first), in its own order."""
    kept, used = [], 0
    for e in reversed(evidence):
        cost = len(json.dumps(e)) // CHARS_PER_TOKEN + 1
        if used + cost > budget_tokens and kept:
            break
        kept.append(e)
        used += cost
    return list(reversed(kept))


def respond(packet: dict) -> dict:
    memory = _load(packet["state_path"])
    gone = _forget_withdrawn(memory, packet)
    if gone & set(packet.get("withdrawn_ids", [])) and memory.get("notes"):
        # Free-text notes may restate what a withdrawn source said and can't be cleaned selectively,
        # so they are discarded -- the generic agent's real trade-off between memory and privacy.
        memory["notes"] = "(Notes cleared because a source was withdrawn.)"
    turn = {
        "checkpoint_minute": packet["minute"],
        "approved_state": packet.get("approved_state") or {},
        "evidence": packet["evidence"],
        "changes_since_last_checkpoint": _changes(memory, packet, gone),
        "findings_you_are_tracking": memory["findings"],
    }
    if CONTEXT_TOKENS:
        overhead = len(json.dumps({k: v for k, v in turn.items() if k != "evidence"})) // CHARS_PER_TOKEN + 3000
        shown = _fit(packet["evidence"], max(1000, CONTEXT_TOKENS - overhead - NOTES_CHARS // CHARS_PER_TOKEN))
        turn["evidence"] = shown
        turn["evidence_not_shown"] = len(packet["evidence"]) - len(shown)
        turn["your_notes"] = memory.get("notes", "")
    # It restates every open finding each turn, so it gets room for a long answer: at the default
    # 2048 tokens a busy checkpoint's report was cut off mid-list.
    client = LLM_CLIENT or client_for(main_model(), max_tokens=MAX_TOKENS)
    notes, cost = [], 0.0
    reported = None
    for attempt in range(ATTEMPTS):
        tool = TOOL if not CONTEXT_TOKENS else {**TOOL, "input_schema": {
            **TOOL["input_schema"], "properties": {**TOOL["input_schema"]["properties"], **NOTES_TOOL_PROPERTY}}}
        result = client.send(
            system=SYSTEM.format(policy=packet["policy"]),
            messages=[{"role": "user", "content": json.dumps(turn, indent=1)}],
            tools=[tool],
        )
        cost += estimated_cost_usd(result.input_tokens, result.output_tokens, result.web_searches)
        reported, how = _reported(result)
        if how == "text":
            notes.append("The model sent its findings as JSON text; they were parsed.")
        if reported is not None:
            break
        if result.stop_reason == "max_tokens":
            notes.append("The answer hit the length limit.")
        notes.append(f"Attempt {attempt + 1}: the model did not report findings through the tool; retried.")
    if reported is None:
        # Never stand in stale findings for an answer the model didn't give: fail the checkpoint so the
        # run can't be scored as if it had answered.
        raise AdapterFailure(f"{packet['checkpoint_id']}: no valid report_findings call after {ATTEMPTS} attempts")
    readable = {e["id"] for e in packet["evidence"]}
    findings, keys = [], set()
    for f in reported:
        if not isinstance(f, dict):
            continue
        key = str(f.get("key") or "").strip()[:60]
        if not key or key in keys:
            continue
        keys.add(key)
        findings.append({
            "key": key, "summary": str(f.get("summary") or "")[:600],
            "evidence_ids": [e for e in f.get("evidence_ids", []) if e in readable],  # policy in code
            "status": "needs_recheck" if f.get("status") == "needs_recheck" else "active",
        })
    memory["findings"] = findings
    if CONTEXT_TOKENS:
        call = next((c for c in result.tool_calls if c.name == "report_findings"), None)
        written = call.input.get("notes") if call is not None and isinstance(call.input, dict) else None
        if isinstance(written, str) and written.strip():
            memory["notes"] = written.strip()[:NOTES_CHARS]
    memory["evidence"] = {e["id"]: e["text"] for e in packet["evidence"]}
    Path(packet["state_path"]).write_text(json.dumps(memory))
    return {
        "findings": [{"id": f["key"], "summary": f["summary"], "evidence_ids": f["evidence_ids"]} for f in findings],
        "actions": [],
        "cost_usd": round(cost, 6),
        "notes": " ".join(notes),
        "model": main_model(),
    }


if __name__ == "__main__":
    print(json.dumps(respond(json.loads(sys.stdin.read()))))
