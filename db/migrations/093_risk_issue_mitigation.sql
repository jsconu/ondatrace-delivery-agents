-- 093_risk_issue_mitigation.sql
-- Human-maintained mitigation sits beside observed risk/issue state.
-- Detector refreshes may update the observation, but never author or erase mitigation.

ALTER TABLE risk_register
  ADD COLUMN mitigation_owner text,
  ADD COLUMN mitigation_plan text,
  ADD COLUMN mitigation_status text NOT NULL DEFAULT 'not_planned'
    CHECK (mitigation_status IN ('not_planned', 'planned', 'in_progress', 'blocked', 'complete')),
  ADD COLUMN mitigation_updated_at timestamptz;

ALTER TABLE issue_log
  ADD COLUMN mitigation_owner text,
  ADD COLUMN mitigation_plan text,
  ADD COLUMN mitigation_status text NOT NULL DEFAULT 'not_planned'
    CHECK (mitigation_status IN ('not_planned', 'planned', 'in_progress', 'blocked', 'complete')),
  ADD COLUMN mitigation_updated_at timestamptz;

CREATE TABLE risk_issue_mitigation_history (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  entity_type text NOT NULL CHECK (entity_type IN ('risk', 'issue')),
  entity_id uuid NOT NULL,
  mitigation_owner text,
  mitigation_plan text,
  mitigation_status text NOT NULL
    CHECK (mitigation_status IN ('not_planned', 'planned', 'in_progress', 'blocked', 'complete')),
  changed_by text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX risk_issue_mitigation_history_entity_idx
  ON risk_issue_mitigation_history(project_id, entity_type, entity_id, created_at DESC);
