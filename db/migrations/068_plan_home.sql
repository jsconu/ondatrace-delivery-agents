-- 068_plan_home.sql
-- Where each project's plan lives, and work that exists only in Ondatrace.
--
-- projects.plan_home: 'ondatrace', 'file_import', or 'connector:<org_connectors.id>'. NULL means the
-- default (pmo_agents.schedule.plan_home): the project's connected planning tool, else its file
-- import, else Ondatrace.
--
-- Ondatrace never asks anyone to copy a task into the other tool: two plans kept by hand drift apart.
-- A person adding a line while the plan lives elsewhere says what's true about it instead:
--   tasks.only_in_ondatrace: it isn't in the plan's own tool (people working from that tool can't
--     see it);
--   tasks.critical_path: it could affect the critical path (the person's judgment; nothing computes
--     a critical path);
--   tasks.hidden_from_user_ids / hidden_from_teams: specific people, or teams by name, who can't
--     see it.
-- Work that is only in Ondatrace, could affect the critical path, and isn't done is surfaced to the
-- project's manager and to leaders. If the same task later arrives from the tool's sync or import,
-- it merges into the line and the flags that no longer hold are cleared.

ALTER TABLE projects ADD COLUMN IF NOT EXISTS plan_home text;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS only_in_ondatrace boolean NOT NULL DEFAULT false;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS critical_path boolean NOT NULL DEFAULT false;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS hidden_from_user_ids uuid[] NOT NULL DEFAULT '{}';
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS hidden_from_teams text[] NOT NULL DEFAULT '{}';
CREATE INDEX IF NOT EXISTS tasks_hidden_critical_idx ON tasks(project_id)
  WHERE only_in_ondatrace AND critical_path;
