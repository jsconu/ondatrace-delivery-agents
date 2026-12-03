-- 055_portfolio_attention.sql
-- Cross-project intelligence and closed-loop management attention.

CREATE TABLE project_relationships (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  source_project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  target_project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  relationship_type text NOT NULL
    CHECK (relationship_type IN ('dependency', 'shared_resource', 'shared_commitment', 'sequence', 'other')),
  description text,
  source_entity_type text,
  source_entity_id uuid,
  target_entity_type text,
  target_entity_id uuid,
  evidence_refs jsonb NOT NULL DEFAULT '[]'::jsonb,
  confidence numeric CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
  active boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (source_project_id <> target_project_id)
);
CREATE INDEX project_relationships_org_idx ON project_relationships(org_id, active);
CREATE INDEX project_relationships_source_idx ON project_relationships(source_project_id, active);
CREATE INDEX project_relationships_target_idx ON project_relationships(target_project_id, active);

CREATE TABLE portfolio_findings (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  finding_type text NOT NULL
    CHECK (finding_type IN (
      'cross_project_impact', 'resource_conflict', 'contradiction',
      'shared_risk', 'decision_needed', 'outcome_follow_up'
    )),
  severity text NOT NULL DEFAULT 'medium'
    CHECK (severity IN ('low', 'medium', 'high', 'critical')),
  headline text NOT NULL,
  explanation text NOT NULL,
  affected_project_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
  evidence_refs jsonb NOT NULL DEFAULT '[]'::jsonb,
  source_finding_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
  decision_needed boolean NOT NULL DEFAULT false,
  decision_deadline timestamptz,
  suggested_action text,
  confidence numeric CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
  status text NOT NULL DEFAULT 'open'
    CHECK (status IN ('open', 'acknowledged', 'resolved', 'dismissed')),
  first_observed_at timestamptz NOT NULL DEFAULT now(),
  last_observed_at timestamptz NOT NULL DEFAULT now(),
  resolved_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX portfolio_findings_attention_idx
  ON portfolio_findings(org_id, status, severity, decision_needed, last_observed_at DESC);

CREATE TABLE contradiction_records (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  project_id uuid REFERENCES projects(id) ON DELETE CASCADE,
  subject_type text NOT NULL,
  subject_key text NOT NULL,
  claim_a jsonb NOT NULL,
  claim_b jsonb NOT NULL,
  evidence_refs jsonb NOT NULL DEFAULT '[]'::jsonb,
  severity text NOT NULL DEFAULT 'medium'
    CHECK (severity IN ('low', 'medium', 'high', 'critical')),
  status text NOT NULL DEFAULT 'open'
    CHECK (status IN ('open', 'resolved', 'dismissed')),
  created_at timestamptz NOT NULL DEFAULT now(),
  resolved_at timestamptz
);
CREATE INDEX contradiction_records_org_idx ON contradiction_records(org_id, status, created_at DESC);

ALTER TABLE decision_records
  ADD COLUMN outcome_status text NOT NULL DEFAULT 'not_tracked'
    CHECK (outcome_status IN ('not_tracked', 'pending', 'improving', 'achieved', 'mixed', 'failed')),
  ADD COLUMN expected_outcome jsonb NOT NULL DEFAULT '{}'::jsonb,
  ADD COLUMN outcome_evidence jsonb NOT NULL DEFAULT '[]'::jsonb,
  ADD COLUMN outcome_checked_at timestamptz,
  ADD COLUMN outcome_summary text;

CREATE TABLE work_actors (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  project_id uuid REFERENCES projects(id) ON DELETE CASCADE,
  actor_type text NOT NULL CHECK (actor_type IN ('human', 'ai_agent', 'service')),
  display_name text NOT NULL,
  external_system text,
  external_actor_id text,
  authority_scope jsonb NOT NULL DEFAULT '[]'::jsonb,
  active boolean NOT NULL DEFAULT true,
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX work_actors_org_idx ON work_actors(org_id, active);
