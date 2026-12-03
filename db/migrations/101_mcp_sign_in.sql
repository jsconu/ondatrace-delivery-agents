-- 101_mcp_sign_in.sql
-- Per-person sign-in for the Ondatrace MCP server over HTTPS (pmo_agents/mcp_auth.py), using the
-- standard OAuth flow MCP clients (Claude, Copilot, ...) speak: an assistant registers itself, the
-- person approves it on an Ondatrace page while signed in, and the assistant gets tokens that act as
-- that person in one organization. Tokens and codes are stored only as SHA-256 hashes.

-- An assistant app that registered itself (RFC 7591 dynamic client registration).
CREATE TABLE IF NOT EXISTS mcp_clients (
  client_id text PRIMARY KEY,
  client_info jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- A sign-in in progress: the assistant's request, waiting for the person to approve or deny it.
CREATE TABLE IF NOT EXISTS mcp_auth_requests (
  id text PRIMARY KEY,
  client_id text NOT NULL REFERENCES mcp_clients(client_id) ON DELETE CASCADE,
  params jsonb NOT NULL,
  expires_at timestamptz NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- What a person approved: one assistant acting as them in one organization. Revoking it ends every
-- token issued under it.
CREATE TABLE IF NOT EXISTS mcp_grants (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  client_id text NOT NULL REFERENCES mcp_clients(client_id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  scopes text[] NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  last_used_at timestamptz,
  revoked_at timestamptz
);
CREATE INDEX IF NOT EXISTS mcp_grants_user_idx ON mcp_grants (user_id, created_at DESC);

-- One-time authorization codes and the access/refresh tokens issued under a grant.
CREATE TABLE IF NOT EXISTS mcp_tokens (
  token_hash text PRIMARY KEY,
  grant_id uuid NOT NULL REFERENCES mcp_grants(id) ON DELETE CASCADE,
  kind text NOT NULL CHECK (kind IN ('code', 'access', 'refresh')),
  params jsonb NOT NULL DEFAULT '{}'::jsonb,
  expires_at timestamptz NOT NULL,
  used_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS mcp_tokens_grant_idx ON mcp_tokens (grant_id);
