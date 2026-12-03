ALTER TABLE user_orgs ADD COLUMN is_owner boolean NOT NULL DEFAULT false;
-- Per-member area toggles an Owner can restrict on a member's own membership row -- default TRUE
-- so upgrading an existing membership never silently locks anyone out; only an Owner explicitly
-- flipping one off changes anything. An Owner (or a site-wide operator) always bypasses both,
-- checked in webapp/auth.py::require_org_access itself.
ALTER TABLE user_orgs ADD COLUMN can_access_portfolio boolean NOT NULL DEFAULT true;
ALTER TABLE user_orgs ADD COLUMN can_access_projects boolean NOT NULL DEFAULT true;
