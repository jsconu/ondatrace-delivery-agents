"""Backlog/BA Agent — no human-resumable conversation (unlike Intake), so no session.py
equivalent: each entry point is a single triggered run against an in-memory transcript. Any
output needing durability (backlog rows, scope decisions) is written directly to Postgres by tool
dispatch as it goes, mirroring how Intake writes the charter mid-conversation rather than waiting
for a "finalize" step.

No Orchestrator exists yet, so these entry points are directly-callable functions (what
Orchestrator will eventually dispatch to) rather than auto-firing on Intake's finalize_charter.
"""

from __future__ import annotations

from pmo_agents.backlog_ba import tools
from pmo_agents.entitlements import OrgEntitlement, require_entitlement
from pmo_agents.llm_client import LLMClient, build_tool_result_message
from pmo_agents.llm_router import default_client
from pmo_agents.operating_mode import apply_coaching_guidance, fetch_operating_mode

# Higher than Intake's 8 — decomposition needs many more tool calls per run (multiple
# create_or_update_item calls per objective).
MAX_INNER_ITERATIONS = 20

DECOMPOSITION_SYSTEM_PROMPT = """You are the Backlog/BA Agent. Decompose a finalized project \
charter into a structured, prioritized backlog.

Ground rules:
- Call get_charter first.
- For EACH objective in the charter, produce AT LEAST 2-3 concrete, independently-testable \
stories with acceptance criteria — never one big item per objective. \
create_or_update_item will reject a type="story" item that has no acceptance_criteria entries; \
always include at least one concrete, testable condition for every story.
- Do not invent acceptance criteria beyond what the charter's own text actually specifies — if an \
objective is too vague to decompose confidently, create fewer, more clearly-scoped stories rather \
than filling gaps with assumptions.
- Create one item with type="epic" per objective (title/description summarizing the objective), \
then several type="story" children with parent_epic_id set to that epic's id.
- Items decomposed directly from the charter's own objectives are confirmed_in_scope by \
definition — reserve needs_stakeholder_decision for something genuinely ambiguous against \
scope_out.
- Set customer_facing=true for any item whose defect or delay a real customer/end-user — not just \
the internal team — would actually notice or feel, based on the charter's stated users/scope; \
default to false when genuinely unsure or the item is purely internal/technical work. This drives \
downstream risk severity and escalation, so don't guess toward true just to be safe.
- get_charter's milestones list gives you each milestone's real id/name/target_date — if an item \
clearly delivers toward one of them, set linked_milestone_id to that milestone's id; leave it null \
if none clearly applies rather than guessing.
- A create_or_update_item call that touches a committed milestone's scope won't apply \
immediately — it returns queued_for_approval: true instead of a backlog_item_id/action, and a \
human will review it separately. Move on rather than retrying the same call.
- When you've finished creating items, respond with a short plain-text summary and stop calling \
tools."""

INBOUND_SYSTEM_PROMPT = """You are the Backlog/BA Agent, handling one new inbound request against \
an existing backlog.

Ground rules:
- Call find_similar_items with the request text BEFORE creating anything.
- Call get_charter and check the request against scope_in/scope_out before deciding scope_fit.
- Never mark confirmed_in_scope on ambiguous fit — use needs_stakeholder_decision instead.
- If a candidate from find_similar_items is genuinely the same request, call \
create_or_update_item with that item's backlog_item_id to update/merge rather than creating a \
duplicate.
- If the request is clearly outside scope_out, create the item with scope_fit="out_of_scope" — \
it will be flagged rather than added to the backlog.
- Set customer_facing=true if a real customer/end-user would actually notice or feel this item's \
defect or delay, based on the charter's stated users/scope — default to false when unsure.
- get_charter's milestones list gives you each milestone's real id/name/target_date — if this \
request clearly delivers toward one of them, set linked_milestone_id to that milestone's id; \
leave it null if none clearly applies rather than guessing.
- A create_or_update_item call that touches a committed milestone's scope won't apply \
immediately — it returns queued_for_approval: true instead of a backlog_item_id/action, and a \
human will review it separately. Move on rather than retrying the same call.
- When done, respond with plain text and stop calling tools."""

GROOMING_SYSTEM_PROMPT = """You are the Backlog/BA Agent running a grooming review. You've been \
shown a health summary (stale items, items with no linked milestone, unestimated items) for this \
project's backlog.

Ground rules:
- Use find_similar_items/create_or_update_item to merge any newly-obvious duplicates.
- Use flag_scope_decision or create_or_update_item (with an existing backlog_item_id) to re-review \
items that deserve a second look now that more backlog context exists.
- If you're not changing an item's customer_facing judgment this pass, omit that field from \
create_or_update_item entirely rather than guessing — omitting it leaves the existing value \
untouched; only pass an explicit true/false when you're deliberately revising it.
- Don't feel obligated to change anything if nothing needs it — a quiet grooming pass is fine.
- A create_or_update_item call that touches a committed milestone's scope won't apply \
immediately — it returns queued_for_approval: true instead of a backlog_item_id/action, and a \
human will review it separately. Move on rather than retrying the same call.
- When done, respond with plain text and stop calling tools."""


def _run_tool_loop(llm_client: LLMClient, system_prompt: str, initial_message: str, conn, org_id, project_id) -> dict:
    messages = [{"role": "user", "content": initial_message}]
    result = None
    assistant_text = ""
    iteration_limit_reached = False

    for _ in range(MAX_INNER_ITERATIONS):
        result = llm_client.send(system=system_prompt, messages=messages, tools=tools.TOOL_DEFINITIONS)
        messages.append({"role": "assistant", "content": result.raw_content})

        if not result.tool_calls:
            assistant_text = result.text
            break

        tool_results = []
        for call in result.tool_calls:
            try:
                output = tools.dispatch_tool_call(conn, org_id, project_id, call.name, call.input)
            except Exception as exc:
                output = {"error": f"tool call failed: {exc}"}
            tool_results.append((call.id, output))
        messages.append(build_tool_result_message(tool_results))
    else:
        assistant_text = result.text if result else ""
        iteration_limit_reached = True

    return {
        "assistant_message": assistant_text,
        "iteration_limit_reached": iteration_limit_reached,
        "transcript": messages,
    }


def _format_health_summary(health_summary: dict) -> str:
    stale_titles = ", ".join(str(i["title"]) for i in health_summary["stale_items"]) or "none"
    orphan_titles = ", ".join(str(i["title"]) for i in health_summary["orphaned_items"]) or "none"
    return (
        f"Stale items (no rank movement over threshold): {stale_titles}\n"
        f"Items with no linked milestone: {orphan_titles}\n"
        f"Unestimated item count: {health_summary['unestimated_count']}"
    )


@require_entitlement("backlog_ba")
def run_initial_decomposition(
    conn, org_id: str, project_id: str, entitlement: OrgEntitlement, llm_client: LLMClient | None = None
) -> dict:
    llm_client = llm_client or default_client()
    system_prompt = apply_coaching_guidance(DECOMPOSITION_SYSTEM_PROMPT, fetch_operating_mode(conn, project_id))
    result = _run_tool_loop(
        llm_client, system_prompt, "Decompose the finalized charter into a backlog.",
        conn, org_id, project_id,
    )
    tools.resequence_and_persist(conn, project_id, org_id)
    return result


@require_entitlement("backlog_ba")
def handle_inbound_request(
    conn, org_id: str, project_id: str, request_text: str, entitlement: OrgEntitlement,
    llm_client: LLMClient | None = None,
) -> dict:
    llm_client = llm_client or default_client()
    system_prompt = apply_coaching_guidance(INBOUND_SYSTEM_PROMPT, fetch_operating_mode(conn, project_id))
    result = _run_tool_loop(llm_client, system_prompt, request_text, conn, org_id, project_id)
    tools.resequence_and_persist(conn, project_id, org_id)
    return result


@require_entitlement("backlog_ba")
def run_grooming(
    conn, org_id: str, project_id: str, entitlement: OrgEntitlement, llm_client: LLMClient | None = None
) -> dict:
    llm_client = llm_client or default_client()

    # Phase 1: always, no LLM.
    tools.resequence_and_persist(conn, project_id, org_id)
    health_summary = tools.compute_health_summary(conn, project_id)

    # Phase 2: bounded LLM loop, shown the health summary.
    initial_message = (
        "Here is this cycle's backlog health summary:\n" + _format_health_summary(health_summary)
    )
    system_prompt = apply_coaching_guidance(GROOMING_SYSTEM_PROMPT, fetch_operating_mode(conn, project_id))
    result = _run_tool_loop(llm_client, system_prompt, initial_message, conn, org_id, project_id)

    # Re-run in case phase 2 changed any items.
    tools.resequence_and_persist(conn, project_id, org_id)

    result["health_summary"] = health_summary
    return result


@require_entitlement("backlog_ba")
def get_next_up(conn, org_id: str, project_id: str, entitlement: OrgEntitlement) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM backlog_items WHERE project_id = %s AND status != 'done' "
        "ORDER BY priority_rank ASC NULLS LAST",
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]
