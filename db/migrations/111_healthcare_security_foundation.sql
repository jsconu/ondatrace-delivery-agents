-- Prepared on an isolated branch. Do not apply to production before deployment approval.
-- Session and password-reset bearer values were historically stored verbatim. This draft changes
-- application writes/lookups to store only SHA-256 digests in the existing token columns. Existing
-- plaintext values cannot be converted safely without retaining their bearer secret, so invalidate
-- them during the eventual approved rollout. Users sign in again; outstanding reset links expire.
DELETE FROM password_reset_tokens;
DELETE FROM sessions;

-- New sessions begin with a stable non-secret identifier for account/session management and a
-- real last-seen timestamp; no legacy rows remain after the invalidation. The session UUID is safe
-- to expose in an authenticated management form because it is not the bearer credential.
ALTER TABLE sessions ADD COLUMN id uuid NOT NULL DEFAULT gen_random_uuid();
ALTER TABLE sessions ADD CONSTRAINT sessions_id_uidx UNIQUE (id);
ALTER TABLE sessions ADD COLUMN last_seen_at timestamptz;
ALTER TABLE sessions ALTER COLUMN last_seen_at SET DEFAULT now();
ALTER TABLE sessions ALTER COLUMN last_seen_at SET NOT NULL;

-- Content-free authentication history. UUIDs are deliberately not cascading foreign keys:
-- deleting an account must not silently erase security history. Retention needs an approved
-- operator procedure; this is not immutable storage against a database administrator.
CREATE TABLE security_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    event_type text NOT NULL CHECK (event_type IN (
        'sign_in_succeeded', 'sign_in_failed', 'session_revoked', 'sessions_revoked',
        'password_reset_requested', 'password_reset_completed', 'password_changed',
        'mfa_enabled', 'mfa_disabled', 'mfa_recovery_codes_rotated', 'mfa_failed'
    )),
    subject_user_id uuid,
    actor_user_id uuid,
    affected_count integer CHECK (affected_count IS NULL OR affected_count BETWEEN 0 AND 1000000)
);
CREATE INDEX security_events_subject_time_idx ON security_events(subject_user_id, occurred_at DESC, id DESC);

CREATE FUNCTION protect_security_events() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'security events are append-only';
END;
$$;
CREATE TRIGGER security_events_no_update_delete
BEFORE UPDATE OR DELETE ON security_events FOR EACH ROW EXECUTE FUNCTION protect_security_events();
CREATE TRIGGER security_events_no_truncate
BEFORE TRUNCATE ON security_events FOR EACH STATEMENT EXECUTE FUNCTION protect_security_events();
REVOKE UPDATE, DELETE, TRUNCATE ON security_events FROM PUBLIC;


-- First resource/disclosure audit tracer-bullet: successful exports only. Content, filenames,
-- recipients, URLs and source text are deliberately excluded. This is not yet a complete read,
-- connector, approval or writeback audit.
CREATE TABLE resource_access_events (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  actor_user_id uuid NOT NULL,
  object_type text NOT NULL CHECK (object_type IN ('project','portfolio','retrospective')),
  object_id uuid NOT NULL,
  action text NOT NULL CHECK (action IN ('export_pdf','export_document')),
  destination text NOT NULL CHECK (destination IN ('browser','google','microsoft')),
  occurred_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX resource_access_events_org_time_idx
  ON resource_access_events(org_id, occurred_at DESC, id DESC);
CREATE INDEX resource_access_events_actor_time_idx
  ON resource_access_events(actor_user_id, occurred_at DESC, id DESC);

CREATE FUNCTION protect_resource_access_events() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'resource access events are append-only';
END;
$$;
CREATE TRIGGER resource_access_events_no_update_delete
BEFORE UPDATE OR DELETE ON resource_access_events
FOR EACH ROW EXECUTE FUNCTION protect_resource_access_events();
CREATE TRIGGER resource_access_events_no_truncate
BEFORE TRUNCATE ON resource_access_events
FOR EACH STATEMENT EXECUTE FUNCTION protect_resource_access_events();
REVOKE UPDATE, DELETE, TRUNCATE ON resource_access_events FROM PUBLIC;
