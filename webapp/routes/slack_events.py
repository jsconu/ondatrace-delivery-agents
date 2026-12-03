"""Slack Events API webhook (Phase D, BACKLOG.md): a real, inbound event from Slack marks the
matching connector's sync as due right now, picked up by the worker's own poll (worker/jobs.py's
connector_sync_triggered job) within about a minute -- instead of waiting up to connector_sync's
own 15-minute interval. The actual sync never runs inline here: Slack expects a response within a
few seconds and retries on anything else, and a full history pull plus DB upserts is not something
this route should gamble on fitting that budget. This is this app's first INBOUND Slack call --
Phase 50's OAuth/pull/push are all calls this app itself initiates.
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from pmo_agents.config import settings
from pmo_agents.connectors.slack_events import verify_slack_signature
from pmo_agents.connectors.slack_lifecycle import apply_message_mutation
from pmo_agents.connectors.tools import mark_connector_sync_pending, resolve_slack_connectors_for_event
from webapp.deps import get_db

router = APIRouter()


def _handle_message_event(conn, payload: dict) -> None:
    """Reconcile signed source mutations locally; queue normal messages for a history pull.

    Edits/deletes refer to the original message identity, which may precede the sync watermark.
    They must be handled before the normal subtype/bot guards; a deletion can retire any message.
    """
    event = payload.get("event") or {}
    team_id = payload.get("team_id")
    channel_id = event.get("channel")
    if not isinstance(team_id, str) or not isinstance(channel_id, str) or not team_id or not channel_id:
        return
    if event.get('subtype') in ('message_changed', 'message_deleted'):
        for connector in resolve_slack_connectors_for_event(conn, team_id, channel_id):
            apply_message_mutation(conn, connector['org_id'], connector['id'], event)
        return
    if event.get('bot_id') or event.get('subtype'):
        return
    for connector in resolve_slack_connectors_for_event(conn, team_id, channel_id):
        mark_connector_sync_pending(conn, connector["id"])


# Mirrors billing.py's own _HANDLERS-per-event-type shape for the Stripe webhook -- the one other
# inbound, signature-verified webhook in this app -- so the route below stays a thin protocol
# adapter (verify, parse, dispatch, respond) and each event type's own handling lives in its own
# named, independently testable function rather than growing inline in the route body.
_EVENT_HANDLERS = {
    "message": _handle_message_event,
}


@router.post("/webhooks/slack/events")
async def slack_events_webhook(request: Request, conn=Depends(get_db)):
    body = await request.body()
    if not verify_slack_signature(
        body,
        request.headers.get("x-slack-request-timestamp", ""),
        request.headers.get("x-slack-signature", ""),
        settings.slack_signing_secret or "",
    ):
        raise HTTPException(status_code=400, detail="invalid signature")

    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid JSON")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="invalid event")

    if payload.get("type") == "url_verification":
        # Slack's own one-time handshake when the Request URL is first saved in the app's Event
        # Subscriptions settings -- echo the challenge back verbatim, nothing else to do.
        return JSONResponse({"challenge": payload.get("challenge", "")})

    if payload.get("type") == "event_callback":
        event = payload.get('event')
        if not isinstance(event, dict) or not isinstance(event.get('type'), str):
            raise HTTPException(status_code=400, detail="invalid event")
        event_type = event['type']
        handler = _EVENT_HANDLERS.get(event_type)
        if handler:
            handler(conn, payload)
        # An unhandled event type is a 200 no-op, never an error -- Slack's own dashboard flags an
        # endpoint with repeated non-2xx responses and can eventually disable the subscription.

    return JSONResponse({"status": "ok"})
