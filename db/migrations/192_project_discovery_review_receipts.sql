-- Per-user discovery attention receipts. Discovery candidate rows are rebuilt after scans,
-- so receipts are keyed by a stable digest of the proposed work's normalized identity,
-- not the ephemeral discovered_work.id.
CREATE TABLE project_discovery_review_receipts (
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  candidate_key text NOT NULL CHECK (length(candidate_key) = 64),
  evidence_hash text NOT NULL CHECK (length(evidence_hash) = 64),
  reviewed_at timestamptz NOT NULL DEFAULT now(),
  remind_after timestamptz,
  PRIMARY KEY (org_id, user_id, candidate_key)
);
CREATE INDEX project_discovery_review_receipts_user_idx
  ON project_discovery_review_receipts (user_id, org_id);
