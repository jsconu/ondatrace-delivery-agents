-- Scoped organization administrator role. Separate draft branch; not applied to production.
ALTER TABLE user_orgs ADD COLUMN is_admin boolean NOT NULL DEFAULT false;
ALTER TABLE user_orgs ADD CONSTRAINT user_orgs_owner_not_admin CHECK (NOT (is_owner AND is_admin));


-- Content-free organization access administration history. User IDs are deliberately not foreign
-- keys so deleting an account does not silently erase who was affected or who performed a change.
CREATE TABLE org_membership_events (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  subject_user_id uuid NOT NULL,
  actor_user_id uuid NOT NULL,
  event_type text NOT NULL CHECK (event_type IN (
    'member_added','member_removed','admin_granted','admin_revoked',
    'owner_granted','owner_revoked','area_access_changed'
  )),
  can_access_portfolio boolean,
  can_access_projects boolean,
  occurred_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX org_membership_events_org_time_idx
  ON org_membership_events(org_id, occurred_at DESC, id DESC);

CREATE FUNCTION protect_org_membership_events() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'organization membership events are append-only';
END;
$$;
CREATE TRIGGER org_membership_events_no_update_delete
BEFORE UPDATE OR DELETE ON org_membership_events
FOR EACH ROW EXECUTE FUNCTION protect_org_membership_events();
CREATE TRIGGER org_membership_events_no_truncate
BEFORE TRUNCATE ON org_membership_events
FOR EACH STATEMENT EXECUTE FUNCTION protect_org_membership_events();
REVOKE UPDATE, DELETE, TRUNCATE ON org_membership_events FROM PUBLIC;


-- One-time organization invitations for people who do not have an Ondatrace account yet.
-- The bearer secret itself is never stored; only its SHA-256 digest is persisted.
CREATE TABLE org_member_invites (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  email text NOT NULL,
  token_hash text NOT NULL UNIQUE CHECK (token_hash ~ '^[0-9a-f]{64}$'),
  invited_by uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  accepted_at timestamptz,
  CHECK (expires_at > created_at)
);
CREATE UNIQUE INDEX org_member_invites_active_email_uidx
  ON org_member_invites(org_id, lower(email)) WHERE accepted_at IS NULL;
CREATE INDEX org_member_invites_expiry_idx
  ON org_member_invites(expires_at) WHERE accepted_at IS NULL;
