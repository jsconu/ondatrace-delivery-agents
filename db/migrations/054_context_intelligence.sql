-- 054_context_intelligence.sql
-- Agentic program-intelligence foundations inspired by the shared operating contract:
-- external evidence stays evidence; proposed state changes are reviewed before changing verified
-- project state; decisions are append-only/superseding; signals carry quality metadata; risks distinguish
-- observed vs. stale vs. resolved; findings can schedule bounded future reviews.

ALTER TABLE inbox_messages
  ADD COLUMN source_reliability numeric NOT NULL DEFAULT 0.70
    CHECK (source_reliability >= 0 AND source_reliability <= 1),
  ADD COLUMN freshness_expires_at timestamptz,
  ADD COLUMN actor_role text,
  ADD COLUMN authority_scope text,
  ADD COLUMN direct_observation boolean NOT NULL DEFAULT true;

CREATE TABLE state_change_proposals (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  project_id uuid REFERENCES projects(id) ON DELETE CASCADE,
  inbox_message_id uuid REFERENCES inbox_messages(id) ON DELETE SET NULL,
  target_type text NOT NULL,
  target_id uuid,
  field_name text NOT NULL,
  proposed_value jsonb NOT NULL,
  current_value jsonb,
  rationale text NOT NULL,
  assumptions jsonb NOT NULL DEFAULT '[]'::jsonb,
  evidence_refs jsonb NOT NULL DEFAULT '[]'::jsonb,
  confidence numeric CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
  impact_time jsonb NOT NULL DEFAULT '{}'::jsonb,
  impact_budget jsonb NOT NULL DEFAULT '{}'::jsonb,
  impact_scope jsonb NOT NULL DEFAULT '{}'::jsonb,
  status text NOT NULL DEFAULT 'open'
    CHECK (status IN ('open', 'accepted', 'rejected', 'deferred')),
  proposed_by text NOT NULL DEFAULT 'agent',
  reviewed_by text,
  reviewed_at timestamptz,
  review_reason text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX state_change_proposals_org_idx ON state_change_proposals(org_id, status, created_at);
CREATE INDEX state_change_proposals_project_idx ON state_change_proposals(project_id, status, created_at);

CREATE TABLE decision_records (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  project_id uuid REFERENCES projects(id) ON DELETE CASCADE,
  decision_key text,
  decision_text text NOT NULL,
  rationale text,
  actor text,
  actor_role text,
  decided_at timestamptz,
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('proposed', 'active', 'superseded', 'withdrawn')),
  evidence_refs jsonb NOT NULL DEFAULT '[]'::jsonb,
  linked_change_proposal_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
  impact_time jsonb NOT NULL DEFAULT '{}'::jsonb,
  impact_budget jsonb NOT NULL DEFAULT '{}'::jsonb,
  impact_scope jsonb NOT NULL DEFAULT '{}'::jsonb,
  supersedes_id uuid REFERENCES decision_records(id) ON DELETE SET NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX decision_records_project_key_uidx
  ON decision_records(project_id, decision_key) WHERE decision_key IS NOT NULL;
CREATE INDEX decision_records_org_idx ON decision_records(org_id, created_at DESC);
CREATE INDEX decision_records_project_idx ON decision_records(project_id, created_at DESC);

ALTER TABLE risk_register
  ADD COLUMN lifecycle_status text NOT NULL DEFAULT 'active'
    CHECK (lifecycle_status IN ('active', 'needs_confirmation', 'resolved', 'dismissed')),
  ADD COLUMN last_observed_at timestamptz,
  ADD COLUMN resolution_evidence jsonb NOT NULL DEFAULT '[]'::jsonb,
  ADD COLUMN resolved_at timestamptz,
  ADD COLUMN resolved_by text;

UPDATE risk_register
SET lifecycle_status = CASE WHEN still_open THEN 'active' ELSE 'resolved' END,
    last_observed_at = COALESCE(updated_at, now()),
    resolved_at = CASE WHEN still_open THEN NULL ELSE updated_at END;

CREATE TABLE follow_up_reviews (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  project_id uuid REFERENCES projects(id) ON DELETE CASCADE,
  entity_type text NOT NULL,
  entity_id uuid,
  review_at timestamptz,
  trigger_type text NOT NULL DEFAULT 'time'
    CHECK (trigger_type IN ('time', 'source_change', 'manual')),
  reason text NOT NULL,
  evidence_refs jsonb NOT NULL DEFAULT '[]'::jsonb,
  status text NOT NULL DEFAULT 'scheduled'
    CHECK (status IN ('scheduled', 'due', 'completed', 'cancelled')),
  created_by text NOT NULL DEFAULT 'agent',
  created_at timestamptz NOT NULL DEFAULT now(),
  completed_at timestamptz,
  CHECK (
    (trigger_type = 'time' AND review_at IS NOT NULL)
    OR trigger_type IN ('source_change', 'manual')
  )
);
CREATE INDEX follow_up_reviews_due_idx
  ON follow_up_reviews(status, review_at) WHERE status IN ('scheduled', 'due');

CREATE VIEW context_intelligence_metrics AS
SELECT
  o.id AS org_id,
  COUNT(scp.id) FILTER (WHERE scp.status = 'open') AS pending_change_count,
  COUNT(scp.id) FILTER (
    WHERE scp.status = 'open'
      AND (
        COALESCE((scp.impact_time->>'critical')::boolean, false)
        OR COALESCE((scp.impact_budget->>'critical')::boolean, false)
        OR COALESCE((scp.impact_scope->>'critical')::boolean, false)
      )
  ) AS critical_pending_change_count,
  AVG(EXTRACT(EPOCH FROM (scp.reviewed_at - scp.created_at)))
    FILTER (WHERE scp.reviewed_at IS NOT NULL) AS avg_change_review_seconds,
  CASE WHEN COUNT(scp.id) FILTER (WHERE scp.status = 'accepted') = 0 THEN NULL
       ELSE AVG(CASE WHEN jsonb_array_length(scp.evidence_refs) > 0 THEN 1.0 ELSE 0.0 END)
         FILTER (WHERE scp.status = 'accepted')
  END AS accepted_change_evidence_coverage
FROM orgs o
LEFT JOIN state_change_proposals scp ON scp.org_id = o.id
GROUP BY o.id;
