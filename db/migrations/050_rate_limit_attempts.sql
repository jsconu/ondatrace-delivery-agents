-- Backs webapp/rate_limit.py's fixed-window login/signup rate limiting with a real, shared
-- Postgres table instead of in-process memory (a security-review finding: the in-memory counter
-- was correct for a single instance but silently stopped protecting anything once this app
-- scaled to more than one Railway service instance, since each process kept its own count).
--
-- No CHECK on `bucket` -- it's a small, fixed set today ("login"/"signup") defined entirely in
-- webapp/rate_limit.py, but a future bucket (e.g. password-reset) shouldn't need a migration to
-- add, matching this codebase's own precedent of leaving another module's enum-like text column
-- unconstrained when the constraint would just be guessing that module's future needs.
--
-- No expiry/cleanup here -- old rows are simply never counted again once outside a bucket's own
-- window, so they're harmless dead weight, not a correctness risk. scripts/
-- cleanup_rate_limit_attempts.py deletes them periodically via the OS's own scheduler, the same
-- "no in-process scheduler, CLI-driven" precedent already established by
-- scripts/enforce_legacy_billing_grace_period.py.
CREATE TABLE rate_limit_attempts (
  id bigserial PRIMARY KEY,
  bucket text NOT NULL,
  client_key text NOT NULL,
  attempted_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON rate_limit_attempts (bucket, client_key, attempted_at);
