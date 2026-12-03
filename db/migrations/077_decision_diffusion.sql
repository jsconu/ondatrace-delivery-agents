-- Only the typed, human-approved execution path records an applied change.
ALTER TABLE decision_records ADD COLUMN applied_change jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE task_sources ADD COLUMN observed_values jsonb NOT NULL DEFAULT '{}'::jsonb;

CREATE TABLE decision_impacts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  decision_id uuid NOT NULL REFERENCES decision_records(id) ON DELETE CASCADE,
  target_project_id uuid NOT NULL,
  artifact_key text NOT NULL,
  label text NOT NULL,
  observation text NOT NULL CHECK (observation IN ('needs_review', 'divergent', 'matches', 'unknown')),
  explanation text NOT NULL,
  expected_value jsonb,
  observed_value jsonb,
  evidence_refs jsonb NOT NULL DEFAULT '[]'::jsonb,
  currently_observed boolean NOT NULL DEFAULT true,
  first_observed_at timestamptz NOT NULL DEFAULT now(),
  last_observed_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, decision_id, artifact_key),
  FOREIGN KEY (org_id, target_project_id) REFERENCES projects(org_id, id) ON DELETE CASCADE
);
CREATE INDEX decision_impacts_decision_idx ON decision_impacts(org_id, decision_id);
