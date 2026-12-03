-- Inferences have their own home. Existing explicit project_relationships are not reclassified.
ALTER TABLE projects ADD CONSTRAINT projects_org_id_id_key UNIQUE (org_id, id);

CREATE TABLE execution_graph_relationships (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  source_project_id uuid NOT NULL,
  target_project_id uuid NOT NULL,
  relationship_type text NOT NULL CHECK (relationship_type IN ('dependency', 'shared_resource')),
  identity_key text NOT NULL,
  inference_key text NOT NULL,
  description text NOT NULL,
  evidence_refs jsonb NOT NULL CHECK (jsonb_typeof(evidence_refs) = 'array' AND jsonb_array_length(evidence_refs) > 0),
  confidence numeric NOT NULL CHECK (confidence BETWEEN 0 AND 1),
  status text NOT NULL DEFAULT 'inferred' CHECK (status IN ('inferred', 'verified', 'rejected')),
  first_observed_at timestamptz NOT NULL DEFAULT now(),
  last_observed_at timestamptz NOT NULL DEFAULT now(),
  currently_observed boolean NOT NULL DEFAULT true,
  reviewed_by text,
  reviewed_at timestamptz,
  review_reason text,
  UNIQUE (org_id, inference_key),
  UNIQUE (org_id, id),
  CHECK (source_project_id <> target_project_id),
  CHECK (last_observed_at >= first_observed_at),
  CHECK (status = 'inferred' OR (reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL)),
  FOREIGN KEY (org_id, source_project_id) REFERENCES projects(org_id, id) ON DELETE CASCADE,
  FOREIGN KEY (org_id, target_project_id) REFERENCES projects(org_id, id) ON DELETE CASCADE
);
CREATE INDEX execution_graph_review_idx ON execution_graph_relationships(org_id, status);

-- Only the typed human-confirmation path writes this link. A shared resource has two directions.
ALTER TABLE project_relationships ADD COLUMN execution_graph_id uuid;
ALTER TABLE project_relationships ADD CONSTRAINT project_relationships_execution_graph_fk
  FOREIGN KEY (org_id, execution_graph_id)
  REFERENCES execution_graph_relationships(org_id, id) ON DELETE CASCADE;
CREATE UNIQUE INDEX project_relationships_execution_graph_direction_uidx
  ON project_relationships(execution_graph_id, source_project_id, target_project_id)
  WHERE execution_graph_id IS NOT NULL;

CREATE UNIQUE INDEX state_change_execution_relationship_uidx
  ON state_change_proposals(org_id, target_id)
  WHERE target_type = 'execution_relationship' AND field_name = 'create';

-- Detector silence changes support, not the human's disposition or resolution history.
ALTER TABLE portfolio_findings ADD COLUMN currently_supported boolean NOT NULL DEFAULT true;
