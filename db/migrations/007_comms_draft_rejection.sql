-- 007_comms_draft_rejection.sql
-- Adds a 'rejected' terminal outcome to comms_drafts' review workflow (draft -> approved|rejected),
-- alongside an optional free-text reason. Postgres CHECK constraints can't be altered in place --
-- drop and recreate, same pattern 005_connectors.sql used to add the first version of this check.

ALTER TABLE comms_drafts DROP CONSTRAINT comms_drafts_approval_status_check;
ALTER TABLE comms_drafts ADD CONSTRAINT comms_drafts_approval_status_check
  CHECK (approval_status IN ('draft', 'approved', 'rejected'));

ALTER TABLE comms_drafts ADD COLUMN rejected_reason text;
