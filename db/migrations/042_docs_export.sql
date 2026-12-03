-- 042_docs_export.sql
-- Per-user Docs OAuth connections (Google Docs / Microsoft Word via Graph). Mirrors
-- user_calendar_connections/user_email_connections' exact shape, minus last_synced_at -- this
-- integration is export-only (no pull direction), so there's no "last synced" concept.
-- Unencrypted at rest -- same flagged, deferred hardening gap the other two connection tables
-- already carry forward, not solved here either.

CREATE TABLE user_docs_connections (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  provider text NOT NULL CHECK (provider IN ('google', 'microsoft')),
  access_token text NOT NULL,
  refresh_token text,
  token_expires_at timestamptz,
  provider_account_email text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER trg_user_docs_connections_updated BEFORE UPDATE ON user_docs_connections
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();  -- reuses the function defined in 001_init.sql
CREATE UNIQUE INDEX user_docs_connections_user_provider_uidx ON user_docs_connections(user_id, provider);

-- Tracks which real Google Doc / Word doc a piece of pmo-agents-generated content was last
-- exported to, so a re-export updates that same document instead of creating a duplicate.
-- source_id is plain text (org_id/project_id/notification_id depending on source_type), not an
-- FK -- mirrors external_source's own established "heterogeneous identity, no single
-- referenceable table" pattern (connectors/tools.py) and comms_drafts.source_refs' own
-- {source_type, source_id} shape, rather than four separate join tables.
CREATE TABLE doc_exports (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_docs_connection_id uuid NOT NULL REFERENCES user_docs_connections(id) ON DELETE CASCADE,
  source_type text NOT NULL CHECK (source_type IN ('portfolio', 'project_status', 'retrospective', 'digest')),
  source_id text NOT NULL,
  external_file_id text NOT NULL,
  external_url text,
  exported_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX doc_exports_connection_source_uidx ON doc_exports(user_docs_connection_id, source_type, source_id);
