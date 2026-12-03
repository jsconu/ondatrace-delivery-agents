-- Meeting platforms that aren't a calendar (Zoom, Webex, Google Meet): each person's own connection,
-- used only to pull finished meeting transcripts automatically (pmo_agents/meeting_platforms).
-- Teams transcripts keep using the Microsoft calendar connection (migration 088).
--
-- A connection is personal and may be reused across organizations; a sync state row says this
-- organization may use it, exactly as meeting_transcript_sync_states does for Teams, so a transcript
-- is never copied into every organization its owner belongs to. Tokens and paging state are
-- encrypted (pmo_agents/encryption.py).
CREATE TABLE meeting_platform_connections (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  provider text NOT NULL CHECK (provider IN ('zoom', 'webex', 'google_meet')),
  access_token text NOT NULL,
  refresh_token text,
  token_expires_at timestamptz,
  provider_account_email text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (user_id, provider)
);
CREATE TRIGGER trg_meeting_platform_connections_updated BEFORE UPDATE ON meeting_platform_connections
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE meeting_platform_sync_states (
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  connection_id uuid NOT NULL REFERENCES meeting_platform_connections(id) ON DELETE CASCADE,
  enabled boolean NOT NULL DEFAULT true,
  checkpoint text,
  last_synced_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, connection_id)
);
CREATE TRIGGER trg_meeting_platform_sync_states_updated BEFORE UPDATE ON meeting_platform_sync_states
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE INDEX meeting_platform_sync_states_connection_idx ON meeting_platform_sync_states(connection_id);

-- The meeting tools a pilot organization meets in, chosen by its Owner at setup (pilot_setup.py).
-- NULL means not answered yet; answering turns meeting transcripts on.
ALTER TABLE orgs ADD COLUMN IF NOT EXISTS pilot_meeting_tools text[];
