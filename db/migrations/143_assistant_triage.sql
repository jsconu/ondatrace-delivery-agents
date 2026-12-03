-- Assistant-funded reading is tracked separately from server model classification.
-- Source deletion cascades this ledger. No source bodies are copied into it.
CREATE TABLE assistant_triage_batches (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  member_id uuid REFERENCES users(id) ON DELETE SET NULL,
  request_id uuid NOT NULL,
  batch_limit integer NOT NULL CHECK (batch_limit BETWEEN 1 AND 5),
  created_at timestamptz NOT NULL,
  expires_at timestamptz NOT NULL,
  UNIQUE(org_id, member_id, request_id),
  UNIQUE(org_id, id),
  CHECK (expires_at > created_at)
);
CREATE TABLE assistant_triage_entries (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL,
  message_id uuid NOT NULL,
  source_revision text NOT NULL CHECK (length(source_revision) = 64),
  batch_id uuid NOT NULL,
  submission_id uuid,
  submission_hash text,
  submitted_at timestamptz,
  disposition_reason text,
  result jsonb,
  UNIQUE(org_id, message_id, source_revision),
  FOREIGN KEY (org_id, message_id) REFERENCES inbox_messages(org_id, id) ON DELETE CASCADE,
  FOREIGN KEY (org_id, batch_id) REFERENCES assistant_triage_batches(org_id, id) ON DELETE CASCADE,
  CHECK ((submitted_at IS NULL AND submission_id IS NULL AND submission_hash IS NULL AND disposition_reason IS NULL AND result IS NULL)
      OR (submitted_at IS NOT NULL AND submission_id IS NOT NULL AND submission_hash IS NOT NULL AND disposition_reason IS NOT NULL AND result IS NOT NULL))
);
CREATE INDEX assistant_triage_batch_entries_idx ON assistant_triage_entries(batch_id);
