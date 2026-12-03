-- 074_two_factor_and_result_feedback.sql
-- Two things serious pilot testers need (2026-09-29):
--
-- 1. Two-factor login with an authenticator app (webapp/two_factor.py). Secrets are encrypted with
--    the app's key (pmo_agents/encryption.py); recovery codes are stored only as SHA-256 hashes.
--    totp_pending_secret holds a secret while someone is setting it up, until they confirm it with a
--    code. totp_last_step stops the same code being used twice. A login whose password was right
--    but still needs its code waits in login_challenges for a few minutes.
--
-- 2. "This is wrong" feedback on a Today item (result_feedback), so a bad finding, change or decision
--    reaches a person instead of disappearing. Reviewed by operators on /admin/feedback.

ALTER TABLE users ADD COLUMN IF NOT EXISTS totp_secret text;
ALTER TABLE users ADD COLUMN IF NOT EXISTS totp_pending_secret text;
ALTER TABLE users ADD COLUMN IF NOT EXISTS totp_enabled_at timestamptz;
ALTER TABLE users ADD COLUMN IF NOT EXISTS totp_last_step bigint;
ALTER TABLE users ADD COLUMN IF NOT EXISTS totp_recovery_hashes jsonb NOT NULL DEFAULT '[]'::jsonb;

CREATE TABLE IF NOT EXISTS login_challenges (
  token text PRIMARY KEY,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  next_path text,
  attempts int NOT NULL DEFAULT 0,
  expires_at timestamptz NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS login_challenges_user_idx ON login_challenges (user_id);

CREATE TABLE IF NOT EXISTS result_feedback (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  item_type text NOT NULL CHECK (item_type IN ('finding', 'proposal', 'decision')),
  item_id uuid NOT NULL,
  user_id uuid REFERENCES users(id) ON DELETE SET NULL,
  user_email text NOT NULL,
  reason text NOT NULL CHECK (reason IN ('wrong', 'not_relevant', 'missing_context', 'other')),
  note text,
  headline text,  -- snapshotted, so the report still reads after the item is resolved or deleted
  status text NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'reviewed')),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS result_feedback_status_idx ON result_feedback (status, created_at DESC);
