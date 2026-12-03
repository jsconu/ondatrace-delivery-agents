CREATE TABLE task_update_log (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  task_id uuid NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  field text NOT NULL CHECK (field IN ('status', 'owner', 'due_date', 'planned_start_date')),
  previous_value text,
  new_value text,
  rationale text NOT NULL,
  status text NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending', 'auto_applied', 'approved', 'rejected')),
  reviewed_by text,
  reviewed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON task_update_log(project_id);
-- At most one open suggestion per (task, field) at a time -- a later scan re-detecting the same
-- field on a task with an unreviewed suggestion already pending skips creating a duplicate,
-- mirroring risk_register/issue_log's upsert-by-natural-key instinct without needing a real upsert.
CREATE UNIQUE INDEX task_update_log_pending_uidx ON task_update_log(task_id, field) WHERE status = 'pending';
