-- 005_connectors.sql
-- Connector layer: pulls external PPM-tool tasks and comms-tool messages into this product's own
-- tables (tasks/comms_log), and delivers already-approved comms_drafts out to a real channel.

-- org_connectors: one row per configured connector INSTANCE (not per connector TYPE). An org can
-- have multiple instances of the same type (two Jira connectors feeding two different projects,
-- or two Slack channels each feeding a different project). Each instance is scoped to exactly one
-- local project, since tasks.project_id/comms_log.project_id are both NOT NULL and there is no
-- multi-project fan-out concept in this pass -- an org needing two external projects synced
-- creates two org_connectors rows. Documented v1 limitation (see connectors/sync.py docstring).
CREATE TABLE org_connectors (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  connector_type text NOT NULL,          -- 'fake_ppm' | 'fake_comms' | future: 'jira' | 'slack' | ...
  category text NOT NULL CHECK (category IN ('ppm', 'comms')),
  display_name text,
  config jsonb NOT NULL DEFAULT '{}'::jsonb,       -- non-secret settings: status_mapping, fake-adapter
                                                    -- scripted fixtures, external board/project keys
  credentials jsonb NOT NULL DEFAULT '{}'::jsonb,   -- secrets; empty for the fake adapter. Unencrypted
                                                    -- at rest in this pass -- follow-up hardening item.
  enabled boolean NOT NULL DEFAULT true,
  last_synced_at timestamptz,             -- inbound pull cursor only; outbound tracked per-attempt
                                           -- in comms_deliveries, not here
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER trg_org_connectors_updated BEFORE UPDATE ON org_connectors
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE INDEX ON org_connectors(org_id);
CREATE INDEX ON org_connectors(project_id);

-- tasks/comms_log: external identity for idempotent upsert-by-identity re-sync, same shape as
-- risk_register's (project_id, risk_key) precedent. external_source captures org_connectors.id
-- (str(uuid)) as PLAIN TEXT, deliberately NOT a foreign key -- deleting/reconfiguring a connector
-- instance later must never cascade into deleting/orphaning previously-synced rows (a hard FK with
-- ON DELETE CASCADE would be destructive; ON DELETE SET NULL would erase the very identity a future
-- re-sync needs to match against). Mirrors risk_register's own plain-string upsert key.
ALTER TABLE tasks ADD COLUMN external_id text;
ALTER TABLE tasks ADD COLUMN external_source text;
CREATE UNIQUE INDEX tasks_external_identity_uidx ON tasks(project_id, external_source, external_id)
  WHERE external_id IS NOT NULL;

ALTER TABLE comms_log ADD COLUMN external_id text;
ALTER TABLE comms_log ADD COLUMN external_source text;
CREATE UNIQUE INDEX comms_log_external_identity_uidx ON comms_log(project_id, external_source, external_id)
  WHERE external_id IS NOT NULL;

-- comms_drafts.approval_status: was a plain hardcoded-'draft' literal with no CHECK constraint --
-- this pass gives it real second meaning ('approved', the interim manual gate before send), so it
-- gets a real CHECK now (unlike tasks.status, which stays deliberately open-vocabulary per-org --
-- approval_status is a fixed two-state workflow field, not an org-customizable rubric input).
ALTER TABLE comms_drafts ADD CONSTRAINT comms_drafts_approval_status_check
  CHECK (approval_status IN ('draft', 'approved'));

-- comms_deliveries: one-to-many per draft (the same approved draft can be sent to multiple
-- channels/destinations), so this cannot be flat columns on comms_drafts. org_connector_id IS a
-- real nullable FK here (ON DELETE SET NULL, not CASCADE) -- unlike tasks/comms_log's
-- external_source, this table is a delivery audit/receipt log, not a live data mirror, so losing
-- the FK link when a connector is later deleted is harmless; connector_type is captured alongside
-- it as plain text for the same readability reason external_source is on tasks/comms_log.
CREATE TABLE comms_deliveries (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  draft_id uuid NOT NULL REFERENCES comms_drafts(id) ON DELETE CASCADE,
  org_connector_id uuid REFERENCES org_connectors(id) ON DELETE SET NULL,
  connector_type text NOT NULL,
  channel text,
  delivery_status text NOT NULL DEFAULT 'sent' CHECK (delivery_status IN ('sent', 'failed')),
  external_message_id text,
  error_detail text,
  sent_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON comms_deliveries(draft_id);

-- TODO(connector-conflict-detection): tasks synced from an external PPM tool are treated as a full
-- mirror of the external tool (last-write-wins on every resync for title/owner/status/dates) --
-- nothing protects a locally-edited title/owner from being overwritten by the next sync. Simplest
-- defensible v1 behavior because there is currently NO other write path to `tasks` at all in this
-- product (only this connector sync and test fixtures ever write to tasks) -- there is nothing real
-- for a resync to silently clobber yet. Revisit (e.g. a locally_modified flag set by a future
-- task-editing feature, checked here before overwrite) once that write path exists.

-- TODO(connector-task-disappearance): unlike risk_register's close_stale_risks, sync_ppm_tasks does
-- not reconcile a task that disappeared from the external tool (deleted upstream) -- it only
-- upserts what pull_tasks returns this run. Out of scope for this pass.
