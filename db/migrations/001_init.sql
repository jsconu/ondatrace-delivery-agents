-- 001_init.sql
-- Foundation schema: all tables from requirements doc 09, plus two additions needed by doc 01
-- (Intake Agent): intake_sessions (resumable conversation state) and
-- projects.intake_confidence (per-field confirmed/inferred/unconfirmed flag).

CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE FUNCTION set_updated_at() RETURNS trigger AS $$
BEGIN
  NEW.updated_at = now();
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Tenancy

CREATE TABLE orgs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE org_entitlements (
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  agent_name text NOT NULL,
  enabled boolean NOT NULL DEFAULT false,
  tier text NOT NULL DEFAULT 'standard',
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, agent_name)
);

-- Charter / Intake

CREATE TABLE projects (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  project_name text,
  sponsor text,
  problem_statement text,
  objectives jsonb NOT NULL DEFAULT '[]'::jsonb,
  success_criteria jsonb NOT NULL DEFAULT '[]'::jsonb,
  scope_in jsonb NOT NULL DEFAULT '[]'::jsonb,
  scope_out jsonb NOT NULL DEFAULT '[]'::jsonb,
  budget_estimate text,
  budget_owner text,
  constraints jsonb NOT NULL DEFAULT '[]'::jsonb,
  assumptions jsonb NOT NULL DEFAULT '[]'::jsonb,
  known_risks jsonb NOT NULL DEFAULT '[]'::jsonb,
  intake_confidence jsonb NOT NULL DEFAULT '{}'::jsonb,
  status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'finalized')),
  created_at timestamptz NOT NULL DEFAULT now(),
  finalized_at timestamptz
);

CREATE TABLE project_stakeholders (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  name text,
  role text,
  org text,
  contact_info jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE project_milestones (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  name text,
  target_date date,
  owner text,
  status text
);

-- Resumable Intake conversation state (new — not in doc 09, required by doc 01)

CREATE TABLE intake_sessions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'completed', 'abandoned')),
  transcript jsonb NOT NULL DEFAULT '[]'::jsonb,
  extracted_state jsonb NOT NULL DEFAULT '{}'::jsonb,
  pending_field text,
  contradictions jsonb NOT NULL DEFAULT '[]'::jsonb,
  open_questions jsonb NOT NULL DEFAULT '[]'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER trg_intake_sessions_updated BEFORE UPDATE ON intake_sessions
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE UNIQUE INDEX intake_sessions_project_uidx ON intake_sessions(project_id);

-- Backlog / BA

CREATE TABLE backlog_items (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  parent_epic_id uuid REFERENCES backlog_items(id) ON DELETE SET NULL,
  title text,
  description text,
  acceptance_criteria jsonb NOT NULL DEFAULT '[]'::jsonb,
  type text,
  scope_fit text,
  scope_fit_reasoning text,
  effort_estimate text,
  priority_score numeric,
  priority_rank integer,
  priority_inputs jsonb NOT NULL DEFAULT '{}'::jsonb,
  linked_milestone_id uuid REFERENCES project_milestones(id) ON DELETE SET NULL,
  status text,
  pinned_override boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER trg_backlog_items_updated BEFORE UPDATE ON backlog_items
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE scope_decisions_queue (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  backlog_item_id uuid REFERENCES backlog_items(id) ON DELETE CASCADE,
  reasoning text,
  status text,
  created_at timestamptz NOT NULL DEFAULT now(),
  resolved_at timestamptz
);

-- Execution

CREATE TABLE tasks (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  backlog_item_id uuid REFERENCES backlog_items(id) ON DELETE SET NULL,
  title text,
  owner text,
  due_date date,
  status text,
  planned_start_date date,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER trg_tasks_updated BEFORE UPDATE ON tasks
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE task_dependencies (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  task_id uuid NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  depends_on_task_id uuid NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  CHECK (task_id <> depends_on_task_id),
  UNIQUE (task_id, depends_on_task_id)
);

CREATE TABLE task_updates (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  task_id uuid NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  update_text text,
  source text,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE comms_log (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  source text,
  author text,
  body text,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- Status / Risk / Portfolio / Comms outputs

CREATE TABLE status_reports (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  overall_status text,
  milestone_status jsonb NOT NULL DEFAULT '{}'::jsonb,
  accomplishments jsonb NOT NULL DEFAULT '[]'::jsonb,
  blockers jsonb NOT NULL DEFAULT '[]'::jsonb,
  stale_items jsonb NOT NULL DEFAULT '[]'::jsonb,
  narrative_summary text,
  confidence text,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE risk_register (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  risk_key text,
  risk_description text,
  category text,
  severity text,
  evidence jsonb NOT NULL DEFAULT '[]'::jsonb,
  first_detected_date date,
  still_open boolean NOT NULL DEFAULT true,
  suggested_action text,
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER trg_risk_register_updated BEFORE UPDATE ON risk_register
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE portfolio_reports (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  portfolio_health jsonb NOT NULL DEFAULT '{}'::jsonb,
  top_risks jsonb NOT NULL DEFAULT '[]'::jsonb,
  budget_rollup jsonb NOT NULL DEFAULT '{}'::jsonb,
  attention_needed jsonb NOT NULL DEFAULT '[]'::jsonb,
  trend text,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE comms_drafts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid REFERENCES projects(id) ON DELETE CASCADE,
  org_id uuid REFERENCES orgs(id) ON DELETE CASCADE,
  audience text,
  draft_text text,
  source_refs jsonb NOT NULL DEFAULT '[]'::jsonb,
  approval_status text,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (project_id IS NOT NULL OR org_id IS NOT NULL)
);

-- Orchestration

CREATE TABLE orchestration_log (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  event_type text,
  routing_decision jsonb NOT NULL DEFAULT '{}'::jsonb,
  conflict_detected boolean NOT NULL DEFAULT false,
  resolution jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- Config (all agent rubrics/routing rules/question trees live here, not in prompts)

CREATE TABLE agent_config (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid REFERENCES orgs(id) ON DELETE CASCADE, -- NULL = global default
  agent_name text NOT NULL,
  config_key text NOT NULL,
  config_value jsonb NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER trg_agent_config_updated BEFORE UPDATE ON agent_config
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();
-- at most one org-specific row per (agent_name, config_key, org)
CREATE UNIQUE INDEX agent_config_org_uidx ON agent_config(agent_name, config_key, org_id)
  WHERE org_id IS NOT NULL;
-- at most one global default row per (agent_name, config_key)
CREATE UNIQUE INDEX agent_config_default_uidx ON agent_config(agent_name, config_key)
  WHERE org_id IS NULL;

-- Helpful indexes for common lookups

CREATE INDEX ON project_stakeholders(project_id);
CREATE INDEX ON project_milestones(project_id);
CREATE INDEX ON backlog_items(project_id);
CREATE INDEX ON tasks(project_id);
CREATE INDEX ON risk_register(project_id);
CREATE INDEX ON agent_config(agent_name, config_key);
