-- 044_backlog_items_external_identity.sql
-- Adds the same external_id/external_source idempotent-upsert pattern tasks/comms_log/
-- inbox_messages already have (migration 005, extended since) -- backlog_items never needed it
-- before, since Backlog/BA's own writes are always LLM-tool-driven, never externally sourced.
-- Project Import (Phase 57) is the first externally-sourced writer of this table: a re-imported
-- row is matched by the source file's own ID column, mirroring the existing idiom exactly.
-- external_source is always the literal string "csv_import" for this feature (not a real
-- org_connectors row -- this feature has no live pull cycle/Protocol/registry entry, so routing
-- it through that abstraction would be a misuse of a category CHECK with no clean fit).

ALTER TABLE backlog_items ADD COLUMN external_id text;
ALTER TABLE backlog_items ADD COLUMN external_source text;
CREATE UNIQUE INDEX backlog_items_external_identity_uidx ON backlog_items(project_id, external_source, external_id)
  WHERE external_id IS NOT NULL;
