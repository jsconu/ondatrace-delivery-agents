-- 045_password_reset.sql
-- Real self-service password recovery -- previously the only way to recover a forgotten password
-- was an operator resetting it by hand via python -m webapp.cli. One-time-use tokens, short TTL,
-- consumed atomically via DELETE...RETURNING (mirrors oauth_states' own one-time-use pattern from
-- migration 029) so a replayed link can never work twice.

CREATE TABLE password_reset_tokens (
  token text PRIMARY KEY,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL
);
CREATE INDEX ON password_reset_tokens(user_id);
