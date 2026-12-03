-- 008_web_auth.sql
-- Real per-user login for the webapp: users authenticate with email+password, are scoped to
-- specific orgs via user_orgs (mirrors org_entitlements' composite-PK per-grant shape from 001),
-- and get a server-side session row (opaque token, not a signed cookie) so logout/revocation is
-- a real DELETE rather than waiting out a client-side cookie's signature validity.

CREATE TABLE users (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  email text NOT NULL,
  password_hash text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
-- case-insensitive uniqueness -- login lookups fold email to lowercase (see webapp/queries.py)
CREATE UNIQUE INDEX users_email_uidx ON users (lower(email));

CREATE TABLE user_orgs (
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, org_id)
);
CREATE INDEX ON user_orgs(org_id);

CREATE TABLE sessions (
  token text PRIMARY KEY,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL
);
CREATE INDEX ON sessions(user_id);
