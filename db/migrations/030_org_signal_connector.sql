-- 030_org_signal_connector.sql
-- Adds a third org_connectors category, 'signal': an ORG-LEVEL connector (no project_id) whose
-- pulled messages feed inbox_messages (org-level, Phase 21's Project Signal Agent) instead of one
-- project's own comms_log. Needed because org_connectors was project-scoped by design (Phase 8) --
-- a Slack channel dedicated to "new work requests" isn't attributable to any project yet, which is
-- the whole point of Project Signal Agent's review workflow.

ALTER TABLE org_connectors ALTER COLUMN project_id DROP NOT NULL;

ALTER TABLE org_connectors DROP CONSTRAINT org_connectors_category_check;
ALTER TABLE org_connectors ADD CONSTRAINT org_connectors_category_check
  CHECK (category IN ('ppm', 'comms', 'signal'));

-- project_id stays REQUIRED for the two existing categories and FORBIDDEN for the new one -- an
-- accidental mismatch becomes a schema error at write time, not a runtime surprise later for
-- list_connectors_for_project/sync_ppm_tasks/sync_comms_messages to discover.
ALTER TABLE org_connectors ADD CONSTRAINT org_connectors_project_id_by_category_check
  CHECK (
    (category IN ('ppm', 'comms') AND project_id IS NOT NULL)
    OR (category = 'signal' AND project_id IS NULL)
  );

-- oauth_states (Phase 50): nullable too, for the org-level Slack connect flow. No separate "kind"
-- column added here -- a NULL project_id already fully discriminates the two flows at the one
-- place that reads it (slack_callback), and nothing else queries this short-lived, consume-on-read
-- table by kind.
ALTER TABLE oauth_states ALTER COLUMN project_id DROP NOT NULL;

-- inbox_messages needs external-identity dedupe for the first time: its only write path until now
-- (the manual paste form) is never repeated for the same message, but sync_signal_messages will
-- re-pull the same channel history on every call. Mirrors tasks_external_identity_uidx /
-- comms_log_external_identity_uidx exactly (005_connectors.sql) -- external_source is plain text
-- (org_connectors.id), deliberately not an FK, so disconnecting a source later never cascades into
-- deleting inbox_messages rows a human may still be reviewing.
ALTER TABLE inbox_messages ADD COLUMN external_id text;
ALTER TABLE inbox_messages ADD COLUMN external_source text;
CREATE UNIQUE INDEX inbox_messages_external_identity_uidx ON inbox_messages(org_id, external_source, external_id)
  WHERE external_id IS NOT NULL;
