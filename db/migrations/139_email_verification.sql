-- Email verification for self-service sign-up (Accounts PRD SIGN-01..04).
-- A person who signs up at /signup confirms their address before their team's trial can start.
-- Everyone who already has an account was invited by an operator, so they count as verified.

ALTER TABLE users ADD COLUMN email_verified_at timestamptz;
UPDATE users SET email_verified_at = created_at WHERE email_verified_at IS NULL;

-- One-time links, stored as a SHA-256 digest like password_reset_tokens (045).
CREATE TABLE email_verification_tokens (
  token text PRIMARY KEY,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL
);
CREATE INDEX ON email_verification_tokens(user_id);
