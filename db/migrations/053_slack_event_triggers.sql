-- Phase D of the background worker (BACKLOG.md): an inbound Slack event marks its connector as
-- due for an out-of-cycle sync, so the worker's own poll (worker/jobs.py's
-- connector_sync_triggered job) picks it up within about a minute instead of waiting up to
-- connector_sync's own 15-minute interval.

-- One row per connector with a sync outstanding. ON CONFLICT means repeated events for the same
-- connector before the worker catches up collapse into one pending sync, not one per event.
-- ON DELETE CASCADE: deleting the connector makes any pending sync for it meaningless.
CREATE TABLE pending_connector_syncs (
  org_connector_id uuid PRIMARY KEY REFERENCES org_connectors(id) ON DELETE CASCADE,
  requested_at timestamptz NOT NULL DEFAULT now()
);
