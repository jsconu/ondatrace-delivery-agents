-- Only the Owner designates leaders (docs/pilot-spec.md: takeaways go to the designated leaders).
-- Someone else who says they lead the PMO is recorded as asking, and works as a project manager
-- until the Owner confirms. Granting or removing the leader role is kept in the membership history.
ALTER TABLE user_orgs ADD COLUMN IF NOT EXISTS leader_requested_at timestamptz;

ALTER TABLE org_membership_events DROP CONSTRAINT IF EXISTS org_membership_events_event_type_check;
ALTER TABLE org_membership_events ADD CONSTRAINT org_membership_events_event_type_check CHECK (event_type IN (
  'member_added','member_removed','admin_granted','admin_revoked',
  'owner_granted','owner_revoked','area_access_changed','leader_granted','leader_revoked'
));
