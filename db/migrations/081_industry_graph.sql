CREATE TABLE industry_project_impacts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  industry_item_id uuid NOT NULL,
  project_id uuid NOT NULL,
  snapshot_key text NOT NULL,
  description text NOT NULL,
  evidence_refs jsonb NOT NULL,
  confidence numeric NOT NULL DEFAULT 0.5 CHECK (confidence BETWEEN 0 AND 1),
  status text NOT NULL DEFAULT 'inferred' CHECK (status IN ('inferred', 'verified', 'rejected')),
  first_observed_at timestamptz NOT NULL DEFAULT now(),
  last_observed_at timestamptz NOT NULL DEFAULT now(),
  currently_observed boolean NOT NULL DEFAULT true,
  reviewed_by text,
  reviewed_at timestamptz,
  review_reason text,
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE CASCADE,
  UNIQUE (org_id, industry_item_id, project_id, snapshot_key),
  CHECK (status = 'inferred' OR (reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL))
);
CREATE UNIQUE INDEX industry_impact_proposal_uidx ON state_change_proposals(org_id, target_id)
 WHERE target_type = 'industry_impact' AND field_name = 'create';
