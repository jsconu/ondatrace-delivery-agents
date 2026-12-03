-- Phase B1 of the background worker (BACKLOG.md).

-- The timezone schedules like "daily at 08:00" are evaluated in. An IANA name; validated by the
-- application (zoneinfo), since SQL has no list of valid names to check against.
ALTER TABLE orgs ADD COLUMN timezone text NOT NULL DEFAULT 'UTC';

-- Whether the worker runs anything for this org. New orgs are on; every org that exists when
-- this migration runs is switched OFF, so nothing starts spending money until an operator opts
-- an org in (python -m webapp.cli set-org-automation).
ALTER TABLE orgs ADD COLUMN automation_enabled boolean NOT NULL DEFAULT true;
UPDATE orgs SET automation_enabled = false;

-- How many times the project signal scan has tried and failed to classify this message. A message
-- whose classification keeps failing stops being retried (and re-billed) after a few attempts.
ALTER TABLE inbox_messages ADD COLUMN scan_attempts integer NOT NULL DEFAULT 0;

-- A calendar or email connection that stopped working (the user revoked access) is surfaced as a
-- notification. connection_id is a plain uuid, not a foreign key: it points at either
-- user_calendar_connections or user_email_connections, and the `kind` distinguishes nothing
-- between them, so the id alone identifies the connection.
ALTER TABLE notifications DROP CONSTRAINT notifications_kind_check;
ALTER TABLE notifications ADD CONSTRAINT notifications_kind_check
  CHECK (kind IN ('digest', 'milestone_stress', 'milestone_success', 'connection_reauth'));
ALTER TABLE notifications ADD COLUMN connection_id uuid;
-- At most one live notice per broken connection, however many times the pull notices.
CREATE UNIQUE INDEX notifications_active_connection_reauth_uidx
  ON notifications (org_id, connection_id, kind)
  WHERE connection_id IS NOT NULL AND status IN ('unread', 'read');
