-- Who works on which project, so Today can follow the person looking at it: a project manager sees
-- their own projects' items, a leader sees portfolio issues first.
CREATE TABLE IF NOT EXISTS project_members (
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  role text NOT NULL DEFAULT 'member' CHECK (role IN ('manager', 'member')),
  added_by text,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (project_id, user_id)
);
CREATE INDEX IF NOT EXISTS project_members_user_idx ON project_members(user_id);

-- A person's own choice of what Today leads with in this org. NULL means the default for their role
-- (webapp/today_scope.py).
ALTER TABLE user_orgs ADD COLUMN IF NOT EXISTS today_focus text
  CHECK (today_focus IN ('portfolio', 'my_projects'));
