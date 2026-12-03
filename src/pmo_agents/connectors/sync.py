"""Inbound entry points: pull external tasks/comms into this product's own tables. These are
directly-callable functions (CLI/test-invoked), matching every other agent's entry-point shape --
they schedule nothing themselves. The background worker (pmo_agents/worker) calls them on a
15-minute cadence for every enabled connector; there is still no webhook receiver.

Deliberate non-goals for this pass:
- No Orchestrator coupling. run_scheduled_cycle's already-tested loop shape (Status -> conditional
  Risk -> conflict-resolve -> conditional Comms) is a settled contract; nothing in the confirmed
  on-demand-only trigger model needs it touched. A future pass can wire these functions into
  run_scheduled_cycle deliberately, not by accident.
- No multi-project fan-out. One org_connectors row feeds exactly one local project_id -- an org
  needing two external projects synced (or one Slack workspace serving two projects via two
  channels) creates two org_connectors rows, not one row mapping many projects.
"""

from __future__ import annotations

from datetime import datetime, timezone

from pmo_agents.connectors import tools
from pmo_agents.connectors.registry import get_connector
from pmo_agents.connectors.status_mapping import map_external_status
from pmo_agents import pilot_setup


def sync_ppm_tasks(conn, org_id: str, org_connector_id: str, since: datetime | None = None) -> dict:
    """Fail-closed via tools.fetch_enabled_connector before doing anything else -- raises
    ConnectorNotFoundError/ConnectorDisabledError/ConnectorCategoryMismatchError. since=None means
    "use the connector's own last_synced_at cursor" (itself None on a first-ever sync, meaning
    "pull everything"); an explicit since overrides that for a manual/backfill run."""
    connector_row = tools.fetch_enabled_connector(conn, org_id, org_connector_id, expected_category="ppm")
    if not pilot_setup.read_allowed(conn, org_id, connector_row["connector_type"]):
        return {**pilot_setup.skipped_read(), "connector_id": org_connector_id}
    effective_since = since if since is not None else connector_row["last_synced_at"]

    credentials = connector_row["credentials"]
    site_id = connector_row["config"].get("site_connector_id")
    if site_id:
        # A project imported from a connected Jira site reads with the site's credentials, refreshed
        # if they need to be (pmo_agents/jira_import.py).
        from pmo_agents.jira_import import site_credentials
        credentials = site_credentials(conn, org_id, site_id)
    adapter = get_connector(connector_row["connector_type"], connector_row["config"], credentials)
    status_mapping = connector_row["config"].get("status_mapping", {})

    external_tasks = adapter.pull_tasks(effective_since)

    tasks_created = 0
    tasks_updated = 0
    unmapped_statuses: list[str] = []
    for external_task in external_tasks:
        mapped_status, was_recognized = map_external_status(external_task.status, status_mapping)
        if not was_recognized and external_task.status_category:
            mapped_status, was_recognized = external_task.status_category, True
        if not was_recognized:
            unmapped_statuses.append(external_task.status)
        _, was_created = tools.upsert_task_from_external(
            conn, connector_row["project_id"], org_connector_id, external_task, mapped_status,
        )
        if was_created:
            tasks_created += 1
        else:
            tasks_updated += 1

    if unmapped_statuses:
        tools.log_unmapped_statuses(conn, org_id, org_connector_id, unmapped_statuses)
    missing = None
    if getattr(adapter, "full_snapshot", False):
        missing = tools.mark_tasks_missing_from_source(
            conn, connector_row["project_id"], org_connector_id, [t.external_id for t in external_tasks],
        )
    tools.update_last_synced_at(conn, org_connector_id)

    result = {
        "synced": True,
        "connector_id": org_connector_id,
        "tasks_created": tasks_created,
        "tasks_updated": tasks_updated,
        "unmapped_statuses": sorted(set(unmapped_statuses)),
    }
    if missing is not None:
        result["tasks_missing"] = missing
    return result


def sync_comms_messages(conn, org_id: str, org_connector_id: str, since: datetime | None = None) -> dict:
    """Same shape as sync_ppm_tasks, expected_category="comms"."""
    connector_row = tools.fetch_enabled_connector(conn, org_id, org_connector_id, expected_category="comms")
    if not pilot_setup.read_allowed(conn, org_id, connector_row["connector_type"]):
        return {**pilot_setup.skipped_read(), "connector_id": org_connector_id}
    effective_since = since if since is not None else connector_row["last_synced_at"]

    adapter = get_connector(connector_row["connector_type"], connector_row["config"], connector_row["credentials"])
    external_comms = adapter.pull_comms(effective_since)

    comms_created = 0
    comms_skipped_duplicate = 0
    for external_comm in external_comms:
        comm_id = tools.upsert_comm_from_external(
            conn, connector_row["project_id"], org_connector_id, connector_row["connector_type"], external_comm,
        )
        if comm_id is not None:
            comms_created += 1
        else:
            comms_skipped_duplicate += 1

    tools.update_last_synced_at(conn, org_connector_id)

    return {
        "synced": True,
        "connector_id": org_connector_id,
        "comms_created": comms_created,
        "comms_skipped_duplicate": comms_skipped_duplicate,
    }


def sync_signal_messages(conn, org_id: str, org_connector_id: str, since: datetime | None = None) -> dict:
    """Same shape as sync_comms_messages, expected_category="signal" -- but writes into
    inbox_messages (org-level) rather than one project's comms_log, since a signal connector has no
    project_id at all. Deliberately NOT @require_entitlement-gated, matching sync_ppm_tasks/
    sync_comms_messages's own precedent of leaving entitlement checks to the LLM-calling step
    (scan_inbox_for_project_signals stays gated; pulling raw messages in does not)."""
    connector_row = tools.fetch_enabled_connector(conn, org_id, org_connector_id, expected_category="signal")
    if not pilot_setup.read_allowed(conn, org_id, connector_row["connector_type"]):
        return {**pilot_setup.skipped_read(), "connector_id": org_connector_id}
    effective_since = since if since is not None else connector_row["last_synced_at"]

    from pmo_agents.connectors.native_signals import PERSONAL_SIGNAL_TYPES
    owner_user_id = None
    if connector_row['connector_type'] in PERSONAL_SIGNAL_TYPES:
        from pmo_agents.connectors.signal_sync import sync_native_signals
        return sync_native_signals(conn, org_id, org_connector_id, since)
    started_at = datetime.now(timezone.utc)
    adapter = get_connector(connector_row["connector_type"], connector_row["config"], connector_row["credentials"])
    external_comms = adapter.pull_comms(effective_since)

    readers = None
    if connector_row["connector_type"] == "slack_signal":
        from pmo_agents.connectors import slack_private
        if slack_private.is_private(connector_row["config"]):
            # Only the channel's current members may read its messages, earlier ones included. None
            # (Slack refused the member list) becomes an empty set: saved, but readable by no one.
            readers = slack_private.refresh_members(
                conn, org_id, org_connector_id, adapter.slack_client, connector_row["credentials"]["bot_token"],
                connector_row["config"]["channel_id"]) or set()

    messages_created = 0
    messages_skipped_duplicate = 0
    for external_comm in external_comms:
        message_id = tools.insert_inbox_message_from_external(
            conn, org_id, org_connector_id, connector_row["connector_type"], external_comm, owner_user_id=owner_user_id,
            readers=readers,
        )
        if message_id is not None:
            messages_created += 1
        else:
            messages_skipped_duplicate += 1

    conn.execute('UPDATE org_connectors SET last_synced_at = %s WHERE id = %s', (started_at, org_connector_id))

    return {
        "synced": True,
        "connector_id": org_connector_id,
        "messages_created": messages_created,
        "messages_skipped_duplicate": messages_skipped_duplicate,
    }
