-- 040_milestone_calendar_events.sql
-- Tracks which of a user's connected calendars a project milestone has been pushed to, and the
-- resulting external event id -- a join table rather than the usual external_id/external_source
-- pair directly on project_milestones (the pattern tasks/comms_log/inbox_messages all use),
-- because a single milestone can legitimately be pushed to MORE than one destination (a user with
-- both Google and Microsoft connected), which a single external_id column can't represent. One
-- row per (milestone, connection) makes a re-push idempotent (update the existing event instead
-- of creating a duplicate) and lets multiple users independently sync the same project's
-- milestones to their own respective calendars.
--
-- ON DELETE CASCADE on both FKs is correct here: this table is a push-tracking receipt, not a
-- data mirror -- losing a row on disconnect or milestone deletion is harmless, since a future
-- push just creates a fresh event.

CREATE TABLE milestone_calendar_events (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  milestone_id uuid NOT NULL REFERENCES project_milestones(id) ON DELETE CASCADE,
  user_calendar_connection_id uuid NOT NULL REFERENCES user_calendar_connections(id) ON DELETE CASCADE,
  external_event_id text NOT NULL,
  pushed_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (milestone_id, user_calendar_connection_id)
);
