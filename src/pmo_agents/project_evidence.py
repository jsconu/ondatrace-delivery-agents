"""Turn the source signals a project was built from into reviewable proposals.

Discovery reconstructs a project from messy signals (ADR-0005), but a freshly reconstructed project has
no tasks, so every deterministic detector finds nothing and the first scan reports "insufficient
data" -- even when the very signal that justified the project describes a date at risk or a staffing
conflict. This reads each linked signal once through evidence_extraction and proposes the risks,
issues and tasks it establishes, each quoting the message it came from, so they appear on Today for a
person to accept (ADR-0004). Nothing here changes verified project state.

Meant to run when a person confirms a discovered project or links discovered work to an existing
one -- a deliberate human action, not a page view -- and costs one extraction per batch of messages.
"""

from __future__ import annotations

from pmo_agents.entitlements import OrgEntitlement, require_entitlement
from pmo_agents.evidence_extraction.agent import extract_proposals
from pmo_agents.evidence_extraction.tools import EvidenceSegment, normalize_text
from pmo_agents.llm_client import LLMClient, for_stage
from pmo_agents.llm_router import default_client
from pmo_agents.source_access import can_read_evidence_refs

PROPOSED_BY = "evidence_extraction"
MAX_MESSAGES_PER_RUN = 20


def fetch_unextracted_evidence(
    conn, project_id: str, limit: int = MAX_MESSAGES_PER_RUN, *,
    org_id: str | None = None, viewer_user_id: str | None = None,
) -> list[dict]:
    rows = [
        dict(r) for r in conn.execute(
            "SELECT pel.inbox_message_id, pel.link_type, im.source, im.author, im.body, "
            "COALESCE(im.occurred_at, im.created_at) AS observed_at "
            "FROM project_evidence_links pel JOIN inbox_messages im ON im.id = pel.inbox_message_id "
            "WHERE pel.project_id = %s AND im.source_state = 'current' AND im.access_mode <> 'revoked' "
            "AND (NOT im.is_personal OR EXISTS (SELECT 1 FROM user_orgs uo WHERE uo.org_id = im.org_id "
            "AND uo.user_id = im.owner_user_id)) AND pel.extracted_at IS NULL "
            "ORDER BY COALESCE(im.occurred_at, im.created_at) LIMIT %s",
            (project_id, limit),
        ).fetchall()
    ]
    if viewer_user_id is None:
        return rows
    if org_id is None:
        project = conn.execute("SELECT org_id FROM projects WHERE id = %s", (project_id,)).fetchone()
        if project is None:
            return []
        org_id = str(project["org_id"])
    return [
        row for row in rows
        if can_read_evidence_refs(
            conn, org_id, viewer_user_id,
            [{"message_id": str(row["inbox_message_id"])}],
        )
    ]


def _message_header(message: dict) -> str:
    when = message["observed_at"].date().isoformat() if message.get("observed_at") else "undated"
    return f"[{message['source']} from {message.get('author') or 'unknown'}, {when}]"


@require_entitlement("project_signals")
def propose_from_project_evidence(
    conn, org_id: str, project_id: str, entitlement: OrgEntitlement,
    llm_client: LLMClient | None = None, viewer_user_id: str | None = None,
) -> dict:
    """Reads this project's not-yet-read linked signals and writes proposals. Returns
    {"messages_read", "proposals"}. Atomic: if the model call fails, nothing is written and the
    messages stay unread for the next attempt."""
    project = conn.execute(
        "SELECT id, project_name FROM projects WHERE id = %s AND org_id = %s", (project_id, org_id)
    ).fetchone()
    if project is None:
        raise ValueError("project not found in this org")
    messages = fetch_unextracted_evidence(
        conn, project_id, org_id=org_id, viewer_user_id=viewer_user_id
    )
    if not messages:
        return {"messages_read": 0, "proposals": 0}

    blocks, segments = [], []
    for message in messages:
        header = _message_header(message)
        blocks.append(f"{header}\n{message['body']}")
        segments.append(EvidenceSegment(
            text_norm=normalize_text(message["body"]),
            ref={"type": "source_signal", "inbox_message_id": str(message["inbox_message_id"]),
                 "source": message["source"], "author": message.get("author")},
            inbox_message_id=str(message["inbox_message_id"]),
        ))

    with conn.transaction():
        ctx = extract_proposals(
            conn, org_id=org_id, project_id=project_id,
            heading=f"Project: {project['project_name']} -- {len(messages)} source message(s)",
            text="\n\n".join(blocks), source="the emails, chats and notes this project was discovered from",
            base_ref={"type": "source_signal"}, proposed_by=PROPOSED_BY, risk_category="reported",
            segments=segments, llm_client=for_stage(llm_client or default_client(), "project_evidence"),
        )
        conn.execute(
            "UPDATE project_evidence_links SET extracted_at = now() "
            "WHERE project_id = %s AND inbox_message_id = ANY(%s::uuid[])",
            (project_id, [str(m["inbox_message_id"]) for m in messages]),
        )
    return {"messages_read": len(messages), "proposals": ctx.proposals_created}
