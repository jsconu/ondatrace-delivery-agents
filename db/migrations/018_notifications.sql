CREATE TABLE notifications (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  project_id uuid REFERENCES projects(id) ON DELETE CASCADE,
  milestone_id uuid REFERENCES project_milestones(id) ON DELETE CASCADE,
  kind text NOT NULL CHECK (kind IN ('digest', 'milestone_stress', 'milestone_success')),
  period_type text CHECK (period_type IN ('daily', 'weekly', 'monthly')),
  period_start date,
  period_end date,
  title text NOT NULL,
  body text NOT NULL,
  status text NOT NULL DEFAULT 'unread' CHECK (status IN ('unread', 'read', 'dismissed')),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON notifications(org_id);
-- Dedupes a still-imminent milestone from re-alerting every cycle it stays in the stress window --
-- once dismissed, a later re-detection (e.g. it slips further) can create a fresh alert. Mirrors
-- task_update_log's own "at most one open suggestion per (task, field)" partial-unique-index trick.
CREATE UNIQUE INDEX notifications_active_milestone_alert_uidx
  ON notifications(project_id, milestone_id, kind) WHERE status IN ('unread', 'read');
