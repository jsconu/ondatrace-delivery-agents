-- An Owner or Admin who sets up and manages the account for their team without overseeing or running projects
-- (pmo_agents/pilot_setup.py). Like a project manager, an account admin receives nothing from other people's own
-- email and meetings; only leaders do.
ALTER TABLE user_orgs DROP CONSTRAINT IF EXISTS user_orgs_work_role_check;
ALTER TABLE user_orgs ADD CONSTRAINT user_orgs_work_role_check
  CHECK (work_role IN ('leader', 'project_manager', 'admin'));
