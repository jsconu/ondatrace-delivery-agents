-- 098_meeting_transcript_progress.sql
-- Bounded Teams transcript calendar scans resume their exact Graph nextLink instead of truncating
-- or restarting a meeting-heavy seven-day window. The application encrypts checkpoint contents.

ALTER TABLE meeting_transcript_sync_states
  ADD COLUMN checkpoint text;

CREATE INDEX meeting_transcript_sync_pending_idx
  ON meeting_transcript_sync_states (org_id, connection_id)
  WHERE enabled AND checkpoint IS NOT NULL;
