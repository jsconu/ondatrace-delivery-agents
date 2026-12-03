-- Host-managed Claude/ChatGPT connector handoff.
-- Deliberately separate from inbox_messages: manual add_signal is org-readable.
-- No background analysis or organization sharing is triggered by inserting here.
CREATE TABLE host_evidence_submissions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  request_id uuid NOT NULL,
  grant_id text,
  host text NOT NULL CHECK (host IN ('claude', 'chatgpt')),
  provider text NOT NULL CHECK (provider IN ('slack','jira','google','microsoft','teams','other')),
  observation text NOT NULL CHECK (char_length(observation) BETWEEN 1 AND 3000),
  source_id text,
  source_url text,
  source_occurred_at timestamptz,
  source_received_at timestamptz NOT NULL DEFAULT now(),
  content_hash text NOT NULL CHECK (char_length(content_hash)=64),
  verification_status text NOT NULL DEFAULT 'unverified_by_ondatrace'
    CHECK (verification_status='unverified_by_ondatrace'),
  access_mode text NOT NULL DEFAULT 'submitter_only'
    CHECK (access_mode='submitter_only'),
  expires_at timestamptz NOT NULL DEFAULT (now() + interval '30 days'),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, user_id, request_id)
);
CREATE INDEX host_evidence_private_list_idx
  ON host_evidence_submissions (org_id, user_id, created_at DESC);
CREATE INDEX host_evidence_expiry_idx ON host_evidence_submissions (expires_at);
COMMENT ON TABLE host_evidence_submissions IS
  'Private unverified host evidence; never query as org-visible inbox messages.';
