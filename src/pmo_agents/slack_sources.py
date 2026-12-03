"""One Slack source in the UI, with channel-level sync and explicit channel-review choices.

Discovery reads metadata only. It never joins a channel or widens evidence permissions. Cache
only complete successful lists; an unavailable workspace must not erase a previous review.
"""
from __future__ import annotations

import json


def workspace_key(connector: dict) -> str:
    return str((connector.get("credentials") or {}).get("team_id") or connector["id"])


def record_channels(conn, org_id: str, connector: dict, channels: list[dict]) -> None:
    from psycopg.types.json import Jsonb
    safe = [{"id": str(c["id"]), "name": str(c["name"]),
             "is_private": bool(c.get("is_private")), "is_member": c.get("is_member", True)}
            for c in channels]
    conn.execute(
        "INSERT INTO slack_channel_reviews (org_id, workspace_key, channels) VALUES (%s, %s, %s) "
        "ON CONFLICT (org_id, workspace_key) DO UPDATE SET channels = EXCLUDED.channels, checked_at = now()",
        (org_id, workspace_key(connector), Jsonb(safe)),
    )


def workspaces(connectors: list[dict]) -> dict[str, dict]:
    """Newest installation per workspace, including an installation with no selected channels."""
    result = {}
    for c in sorted(connectors, key=lambda c: str(c.get("created_at") or "")):
        if c["connector_type"] == "slack_signal" and c.get("project_id") is None:
            result[workspace_key(c)] = c
    return result


def refresh(conn, org_id: str, client=None) -> dict:
    from pmo_agents import pilot_setup
    from pmo_agents.connectors.slack_client import RealSlackClient
    from pmo_agents.connectors.tools import list_org_connectors
    if not pilot_setup.read_allowed(conn, org_id, "slack_signal"):
        return pilot_setup.skipped_read()
    client = client or RealSlackClient()
    errors, checked = {}, 0
    for key, c in workspaces(list_org_connectors(conn, org_id, category="signal")).items():
        try:
            with conn.transaction():
                channels = client.list_channels(c["credentials"]["bot_token"], include_private=True)
                record_channels(conn, org_id, c, channels)
                checked += 1
        except Exception as exc:
            errors[key] = type(exc).__name__  # no tokens or provider response text in page messages
    return {"workspaces_checked": checked, "errors": errors}


def pending_channels(reviews: list[dict], selected: set[tuple[str, str]]) -> list[dict]:
    """A rename or a same-sized replacement is distinguished by workspace + channel ID."""
    pending = []
    for review in reviews:
        workspace = review["workspace_key"]
        acknowledged = set(review.get("acknowledged_ids") or [])
        for c in review["channels"]:
            key = (workspace, c["id"])
            if (key not in selected or c.get("is_member") is False) and c["id"] not in acknowledged:
                pending.append({**c, "workspace_key": workspace,
                                "key": json.dumps(key, separators=(",", ":"))})
    return pending


def summary(conn, org_id: str, connectors: list[dict], freshness: dict) -> dict:
    slack = [c for c in connectors if c["connector_type"] == "slack_signal"]
    # Membership/credentials are never sent into the template. Private channel names are only
    # shown on the existing Owner-only management surface; Today and Sources get a count.
    selected = {(c["workspace_key"], c["channel_id"]) for c in slack if c["enabled"] and c["channel_id"]}
    keys = {c["workspace_key"] for c in slack}
    reviews = conn.execute(
        "SELECT workspace_key, channels, acknowledged_ids, checked_at FROM slack_channel_reviews "
        "WHERE org_id = %s AND workspace_key = ANY(%s)", (org_id, list(keys)),
    ).fetchall() if keys else []
    pending = pending_channels([dict(r) for r in reviews], selected)
    failures = [c for c in slack if freshness.get(c["id"], {}).get("state") in ("failing", "reconnect", "stale")]
    return {"present": bool(slack), "connected_count": len(selected), "workspace_count": len(keys),
            "workspace_names": sorted({c.get("workspace_name") or "Slack workspace" for c in slack}),
            "pending": pending, "pending_count": len(pending), "needs_attention": bool(failures),
            "channels": slack, "checked_at": max((r["checked_at"] for r in reviews), default=None)}


def acknowledge(conn, org_id: str, channel_keys: list[str]) -> None:
    """Acknowledge only IDs actually shown in the submitted page, preserving a concurrent new ID."""
    grouped: dict[str, list[str]] = {}
    for value in channel_keys:
        try:
            workspace, channel = json.loads(value)
        except (ValueError, TypeError):
            continue
        if isinstance(workspace, str) and isinstance(channel, str):
            grouped.setdefault(workspace, []).append(channel)
    for workspace, ids in grouped.items():
        conn.execute(
            "UPDATE slack_channel_reviews SET acknowledged_ids = ARRAY("
            "SELECT DISTINCT value FROM unnest(acknowledged_ids || ARRAY("
            "SELECT c->>'id' FROM jsonb_array_elements(channels) c WHERE c->>'id' = ANY(%s))) value) "
            "WHERE org_id = %s AND workspace_key = %s", (ids, org_id, workspace),
        )
