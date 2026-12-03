-- 088_meeting_transcript_sync.sql
-- Per-organization opt-in for using one person's Microsoft calendar connection to retrieve
-- Teams transcripts. The connection itself is personal and can be reused across orgs; this table
-- prevents a transcript from being copied into every org the user happens to belong to.
--
-- user_calendar_connections.transcripts_enabled (migration 060) means the stored OAuth grant
-- includes the transcript scopes. A row here means this org may use that grant for meeting
-- ingestion. Both are required, and orgs.meeting_analysis_enabled remains the Owner-level gate.

CREATE TABLE meeting_transcript_sync_states (
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  connection_id uuid NOT NULL REFERENCES user_calendar_connections(id) ON DELETE CASCADE,
  last_synced_at timestamptz,
  enabled boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, connection_id)
);
CREATE TRIGGER trg_meeting_transcript_sync_states_updated BEFORE UPDATE ON meeting_transcript_sync_states
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE INDEX meeting_transcript_sync_states_connection_idx ON meeting_transcript_sync_states(connection_id);
