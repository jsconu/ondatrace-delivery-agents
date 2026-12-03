-- ADR-0004/0005: normalized interpretations of evidence, never authorized project state.
CREATE TABLE evidence_claims (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  project_id uuid NOT NULL,
  subject_type text NOT NULL CHECK (subject_type IN ('project', 'task')),
  subject_id uuid NOT NULL,
  predicate text NOT NULL,
  normalized_value jsonb NOT NULL,
  value_type text NOT NULL CHECK (value_type IN ('date', 'status', 'text', 'hours')),
  comparison_scope text NOT NULL DEFAULT 'current',
  source_key text NOT NULL,
  source_kind text NOT NULL,
  authority_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
  evidence_refs jsonb NOT NULL DEFAULT '[]'::jsonb,
  origin_proposal_id uuid REFERENCES state_change_proposals(id) ON DELETE CASCADE,
  claim_key text NOT NULL,
  confidence numeric CHECK (confidence BETWEEN 0 AND 1),
  active boolean NOT NULL DEFAULT true,
  first_observed_at timestamptz NOT NULL DEFAULT now(),
  last_observed_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, claim_key),
  FOREIGN KEY (org_id, project_id) REFERENCES projects(org_id, id) ON DELETE CASCADE
);
CREATE INDEX evidence_claims_subject_idx ON evidence_claims(org_id, subject_type, subject_id, comparison_scope) WHERE active;

ALTER TABLE contradiction_records
  ADD COLUMN conflict_type text NOT NULL DEFAULT 'value'
    CHECK (conflict_type IN ('value', 'delivery_commitment', 'resource_capacity')),
  ADD COLUMN comparison_key text,
  ADD COLUMN explanation text,
  ADD COLUMN first_observed_at timestamptz NOT NULL DEFAULT now(),
  ADD COLUMN last_observed_at timestamptz NOT NULL DEFAULT now();
CREATE UNIQUE INDEX contradiction_comparison_uidx ON contradiction_records(org_id, comparison_key)
  WHERE comparison_key IS NOT NULL;
