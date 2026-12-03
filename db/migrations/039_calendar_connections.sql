-- 039_calendar_connections.sql
-- Per-user calendar OAuth connections (Google Calendar / Microsoft Graph). Deliberately NOT
-- org_connectors -- that table has no user_id column and is the wrong shape for a genuinely
-- personal connection (a user's own calendar, not a shared org/project credential). Credentials
-- are stored as plain columns, not jsonb like org_connectors.credentials, since token-refresh
-- logic needs to read/write access_token/refresh_token/token_expires_at as structured fields, not
-- reach into a blob. Unencrypted at rest -- same flagged, deferred hardening gap
-- org_connectors.credentials already carries forward from Phase 8, not solved here either.

CREATE TABLE user_calendar_connections (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  provider text NOT NULL CHECK (provider IN ('google', 'microsoft')),
  access_token text NOT NULL,
  refresh_token text,
  token_expires_at timestamptz,
  provider_account_email text,
  last_synced_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER trg_user_calendar_connections_updated BEFORE UPDATE ON user_calendar_connections
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();  -- reuses the function defined in 001_init.sql
CREATE UNIQUE INDEX user_calendar_connections_user_provider_uidx ON user_calendar_connections(user_id, provider);

-- oauth_states.org_id widens to nullable, mirroring exactly how project_id was widened in
-- migration 030 for the identical reason -- a personal calendar connection has no org/project
-- scope at all. provider already defaults 'slack' and is genuinely generic (029's own comment
-- already anticipated a future Google/Microsoft OAuth integration reusing this same table).
ALTER TABLE oauth_states ALTER COLUMN org_id DROP NOT NULL;
