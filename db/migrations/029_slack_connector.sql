-- CSRF state tracking for OAuth connect flows (Phase 50: Slack, the first). Generic on the
-- `provider` column rather than Slack-specific -- a future Google/Microsoft OAuth integration
-- reuses this same table rather than growing its own. One-time-use is enforced by atomic
-- consume-on-read (DELETE ... RETURNING) at the callback route, not a separate used_at flag.
CREATE TABLE oauth_states (
  token text PRIMARY KEY,
  provider text NOT NULL DEFAULT 'slack',
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL
);
CREATE INDEX ON oauth_states(org_id);
