-- Keep a content-free request tombstone until normal expiry to prevent
-- an MCP host retry from resurrecting an explicitly deleted private note.
-- The original observation and source identifiers are wiped on deletion.
ALTER TABLE host_evidence_submissions
  ADD COLUMN deleted_at timestamptz;
CREATE INDEX host_evidence_live_list_idx
  ON host_evidence_submissions (org_id, user_id, created_at DESC)
  WHERE deleted_at IS NULL;
COMMENT ON COLUMN host_evidence_submissions.deleted_at IS
  'Deleted entries retain only minimal routing/idempotency metadata until scheduled expiry; content and source identifiers are scrubbed.';
