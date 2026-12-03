"""Project Signal Agent -- scans an org's unreviewed inbox for signals that describe substantial
work Ondatrace should organize. The work may be newly requested, already underway, inconsistently named,
or not yet represented as a clean project anywhere.

A flagged signal remains evidence, not a project. Workspace discovery groups related signals,
proposes candidate initiatives/aliases, compares them with existing projects, and asks for human
correction when boundaries are ambiguous. Ondatrace never silently creates or merges projects.

Deliberately NOT a multi-step tool-use loop like every other agent here -- each inbox message gets
one independent classification, no back-and-forth needed. Deliberately NOT in orchestrator_agent --
Orchestrator is zero-LLM by design (see routing.py's own docstring); this needs real judgment, so
it gets its own home, like every other judgment-requiring capability in this codebase.

Meant to be triggered on a schedule via the OS's own scheduler (same precedent as the calibration
pipeline's weekly discovery job) -- never from a page view; pasting a message into the inbox
(webapp/routes/suggestions.py) is a pure DB write, zero LLM cost, entirely separate from this scan.
"""

from __future__ import annotations

from hashlib import sha256
import json

from pmo_agents.llm_usage import AIUsageLimitError

from concurrent.futures import ThreadPoolExecutor

from pmo_agents.agent_contract import apply_agent_contract
from pmo_agents.entitlements import OrgEntitlement, require_entitlement
from pmo_agents.config import settings
from pmo_agents.llm_client import LLMClient, for_model, for_stage
from pmo_agents.llm_router import default_client, light_model
from pmo_agents.project_signal_agent import tools
from pmo_agents.workspace_discovery import refresh_workspace_discovery

SYSTEM_PROMPT = """You are the Work Signal Agent. You'll be shown ONE message (an email, chat
excerpt, meeting transcript, or other work signal) at a time.

Judge whether this message is evidence that substantial coordinated work exists -- work Ondatrace should
help organize. Most real work does NOT arrive as a request to start a project. It shows up as a
status update, a blocker, a date at risk, a dependency, a staffing conflict, or a decision someone
needs, about an initiative that may never have been written down anywhere. Those messages count:
flag them. A new request for substantial work counts too.

Do not flag messages with no substantial work behind them: social chatter, facilities or HR notices,
IT housekeeping, requests for a link or a file, or a single small task that stands on its own.

If it is evidence of substantial work, call flag_project_signal with:
- the initiative's own short name as people in the message call it (e.g. "Ledger Move", "Beacon",
  "SOC 2 Type II") -- not a description of this particular message; and
- a 1-2 sentence rationale describing what work appears to exist.

Do not force a project boundary. Do not decide whether similarly named work is the same initiative;
the workspace-discovery layer handles that using multiple signals and existing projects. Never
invent owners, dates, scope, or commitments the message does not contain."""


# How many messages are classified at once. Tests that script responses in order set this to 1.
CLASSIFY_CONCURRENCY = 8
# A flag without the work's name is asked for again once; after that the message counts as failed
# (left unreviewed and retried next scan, like an outage), never crashing the scan for the others.
CLASSIFY_ATTEMPTS = 2


def _classification_version() -> str:
    """Fingerprint every input that can change the classifier's intended judgment."""
    payload = json.dumps(
        {
            "system": apply_agent_contract(SYSTEM_PROMPT),
            "tools": tools.TOOL_DEFINITIONS,
            "model": light_model(),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return sha256(payload.encode("utf-8")).hexdigest()


def _well_formed(call) -> bool:
    name = call.input.get("suggested_name") if isinstance(call.input, dict) else None
    return isinstance(name, str) and bool(name.strip())


@require_entitlement("project_signals")
def scan_inbox_for_project_signals(
    conn, org_id: str, entitlement: OrgEntitlement, max_messages: int = 50,
    llm_client: LLMClient | None = None, max_ai_classifications: int | None = None,
) -> dict:
    # Sorting a message is a small, high-volume call: the light tier does it at a fraction of the
    # cost (llm_router.light_model()).
    llm_client = for_stage(for_model(llm_client or default_client(), light_model()), "classification")
    messages = tools.fetch_unreviewed_inbox_messages(conn, org_id, max_messages)
    classification_version = _classification_version()

    # Exact repeat classifications are deterministic with respect to this agent's input: it sees
    # only source, author and body. Reuse a still-readable prior result before paying for another
    # light-tier call. This is deliberately exact-match only; near-duplicates still go to the model.
    reused = {}
    pending = []
    batch_duplicate_of = {}
    first_pending_by_input = {}
    for index, message in enumerate(messages):
        prior = tools.fetch_reusable_classification(
            conn, org_id, message, classification_version,
        )
        if prior is not None:
            reused[index] = prior
            continue

        # A connector can deliver the same exact message more than once in one pull. None of those
        # rows is reviewed yet, so the DB reuse lookup above cannot help. Classify one representative
        # per exact classifier input and reuse that result for its same-scan duplicates. Keep the
        # same personal-owner boundary used by persisted reuse.
        input_key = (
            message.get("source"),
            message.get("author"),
            message.get("body"),
            bool(message.get("is_personal")),
            str(message.get("owner_user_id") or "") if message.get("is_personal") else "",
        )
        representative = first_pending_by_input.get(input_key)
        if representative is None:
            first_pending_by_input[input_key] = index
            pending.append((index, message))
        else:
            batch_duplicate_of[index] = representative

    if max_ai_classifications is not None:
        pending = pending[:max(0, max_ai_classifications)]

    def classify(message: dict):
        prompt = (
            f"Source: {message['source']}\n"
            f"Author: {message.get('author') or 'unknown'}\n"
            f"Message:\n{message['body']}"
        )
        try:
            for _ in range(CLASSIFY_ATTEMPTS):
                result = llm_client.send(
                    system=apply_agent_contract(SYSTEM_PROMPT),
                    messages=[{"role": "user", "content": prompt}],
                    tools=tools.TOOL_DEFINITIONS,
                )
                if all(_well_formed(c) for c in result.tool_calls if c.name == "flag_project_signal"):
                    return result, None
            return None, ValueError("the classifier flagged this message without naming the work")
        except Exception as exc:  # noqa: BLE001 -- one bad message must never abort the whole scan
            return None, exc

    # The model calls are independent, so they run concurrently -- a person clicking "Organize" on a
    # few dozen pasted messages otherwise waits for each call in turn. Everything touching the
    # database stays on this thread, in message order.
    with ThreadPoolExecutor(max_workers=max(1, min(CLASSIFY_CONCURRENCY, len(pending) or 1))) as pool:
        model_outcomes = list(pool.map(classify, [message for _, message in pending]))
    outcomes = {index: outcome for (index, _), outcome in zip(pending, model_outcomes)}

    # Only successful representative classifications may seed same-scan reuse. If the representative
    # hit an outage or malformed response, duplicates remain new for a later scan rather than being
    # charged a failed attempt they never made.
    batch_reused = {}
    for index, representative in batch_duplicate_of.items():
        outcome = outcomes.get(representative)
        if outcome is None:
            continue
        result, exc = outcome
        if exc is not None or result is None:
            continue
        batch_reused[index] = {
            "suggestions": [
                {
                    "suggested_name": call.input["suggested_name"].strip(),
                    "rationale": str(call.input.get("rationale") or ""),
                }
                for call in result.tool_calls
                if call.name == "flag_project_signal"
            ]
        }

    suggestions_created = 0
    errors: dict[str, str] = {}
    for index, message in enumerate(messages):
        cached = reused.get(index) or batch_reused.get(index)
        if cached is not None:
            for suggestion in cached["suggestions"]:
                tools.create_project_suggestion(
                    conn, org_id, message["id"], suggestion["suggested_name"], suggestion["rationale"],
                )
                suggestions_created += 1
            tools.mark_inbox_message_reviewed(conn, message["id"], classification_version)
            continue

        if index not in outcomes:
            continue  # Paid-call allowance exhausted; leave this fresh message for the next scan.
        result, exc = outcomes[index]
        if exc is not None:
            errors[str(message["id"])] = str(exc)
            continue  # leave status='new' so a genuinely transient failure gets retried next scan

        for call in result.tool_calls:
            if call.name == "flag_project_signal":
                tools.create_project_suggestion(
                    conn, org_id, message["id"], call.input["suggested_name"].strip(),
                    str(call.input.get("rationale") or ""),
                )
                suggestions_created += 1
        tools.mark_inbox_message_reviewed(conn, message["id"], classification_version)

    # Only count an attempt against the messages when the classifier worked for at least one other
    # message in this scan. If every call failed it is far more likely an outage than a run of bad
    # messages, and counting it would write off a whole backlog after a few minutes of downtime.
    # (A lone message that always fails is therefore still retried each scan, at one call each.)
    # Cached successes do not prove the provider is healthy. Only compare failures with the
    # classifications actually attempted in this scan when deciding whether to consume retries.
    if errors and len(errors) < len(outcomes):
        retry_errors = [
            str(messages[index]["id"]) for index, (_, exc) in outcomes.items()
            if exc is not None and not isinstance(exc, AIUsageLimitError)
        ]
        if retry_errors:
            tools.record_failed_scan_attempts(conn, retry_errors)

    discovery = refresh_workspace_discovery(conn, org_id)
    return {
        "messages_scanned": len(reused) + len(batch_reused) + len(outcomes) - len(errors),
        "messages_deferred_for_ai_limit": len(messages) - len(reused) - len(batch_reused) - len(outcomes),
        "work_signals_created": suggestions_created,
        "suggestions_created": suggestions_created,
        "discovery_candidates": discovery["candidates"],
        "discovery_ambiguities": discovery["ambiguities"],
        "errors": errors,
        "classifications_reused": len(reused) + len(batch_reused),
        "same_scan_classifications_reused": len(batch_reused),
        "ai_classifications": len(pending),
        "ai_pause": next(
            (str(exc) for _, exc in model_outcomes if isinstance(exc, AIUsageLimitError)),
            None,
        ),
    }
