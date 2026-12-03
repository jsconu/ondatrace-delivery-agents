"""Outbound entry point: deliver an already-approved comms_drafts row to a real channel.

Fails closed unless the draft has already been through the interim manual approval step
(connectors.tools.mark_draft_approved) -- mirrors check_entitlement's and Comms Agent's own
severity-acknowledgment guardrail's fail-closed instinct, applied here: never let an unreviewed
draft reach a real channel.
"""

from __future__ import annotations

from pmo_agents.connectors import tools
from pmo_agents.connectors.errors import DraftNotApprovedError
from pmo_agents.connectors.registry import get_connector


def _resolve_channel(channel: str | None, config: dict, audience: str) -> str | None:
    if channel is not None:
        return channel
    channel_by_audience = config.get("channel_by_audience", {})
    if audience in channel_by_audience:
        return channel_by_audience[audience]
    return config.get("default_channel")


def send_comms_draft(conn, org_id: str, draft_id: str, org_connector_id: str, channel: str | None = None) -> dict:
    """Adapter exceptions are caught and recorded as a delivery_status='failed' comms_deliveries
    row, never propagated raw -- mirrors orchestrator_agent.agent.dispatch_specialist's
    failure-tolerance style."""
    draft = tools.fetch_draft_for_send(conn, draft_id)
    if draft is None:
        raise ValueError(f"no comms_drafts row found with id {draft_id!r}")
    if draft["approval_status"] != "approved":
        raise DraftNotApprovedError(draft_id, draft["approval_status"])

    connector_row = tools.fetch_enabled_connector(conn, org_id, org_connector_id, expected_category="comms")
    resolved_channel = _resolve_channel(channel, connector_row["config"], draft["audience"])

    adapter = get_connector(connector_row["connector_type"], connector_row["config"], connector_row["credentials"])

    try:
        result = adapter.send_message(resolved_channel, draft["draft_text"])
    except Exception as exc:
        delivery_id = tools.insert_delivery_record(
            conn, draft_id, org_connector_id, connector_row["connector_type"], resolved_channel,
            delivery_status="failed", error_detail=str(exc),
        )
        return {"sent": False, "delivery_id": delivery_id, "external_message_id": None, "error": str(exc)}

    delivery_id = tools.insert_delivery_record(
        conn, draft_id, org_connector_id, connector_row["connector_type"], resolved_channel,
        delivery_status="sent", external_message_id=result.external_message_id,
    )
    return {"sent": True, "delivery_id": delivery_id, "external_message_id": result.external_message_id, "error": None}
