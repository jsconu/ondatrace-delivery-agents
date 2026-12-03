-- 041_email_connections.sql
-- Per-user email OAuth connections (Gmail / Microsoft Graph mail). Byte-for-byte the same shape as
-- user_calendar_connections (039) -- a personal email account is the identical kind of per-user
-- credential a personal calendar is, so it gets the identical table shape, not a variant. NOT
-- org_connectors -- that table has no user_id column and is the wrong shape for a personal
-- connection (mirrors 039's own reasoning exactly). Credentials stored as plain columns, not
-- jsonb, since token-refresh logic needs to read/write access_token/refresh_token/token_expires_at
-- as structured fields. Unencrypted at rest -- same flagged, deferred hardening gap
-- org_connectors.credentials/user_calendar_connections already carry forward, not solved here.
--
-- No oauth_states migration needed -- org_id was already made nullable in 039 for the identical
-- "a personal connection has no org/project scope" reason. No comms_deliveries migration needed
-- either -- org_connector_id is already a nullable FK there.

CREATE TABLE user_email_connections (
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
CREATE TRIGGER trg_user_email_connections_updated BEFORE UPDATE ON user_email_connections
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();  -- reuses the function defined in 001_init.sql
CREATE UNIQUE INDEX user_email_connections_user_provider_uidx ON user_email_connections(user_id, provider);
