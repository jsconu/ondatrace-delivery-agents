-- 097_attention_candidate_indexes.sql
-- Reduce database filtering/sort work before live permission checks and exact materiality scoring.
-- These indexes do not cache rank, visibility or authority.

CREATE INDEX portfolio_findings_open_attention_order_idx
  ON portfolio_findings (
    org_id,
    (CASE severity
      WHEN 'critical' THEN 0
      WHEN 'high' THEN 1
      WHEN 'medium' THEN 2
      ELSE 3
    END),
    decision_needed DESC,
    last_observed_at DESC,
    id
  )
  WHERE status = 'open';

CREATE INDEX portfolio_findings_open_projects_gin_idx
  ON portfolio_findings USING GIN (affected_project_ids)
  WHERE status = 'open';

CREATE INDEX state_change_proposals_open_attention_order_idx
  ON state_change_proposals (org_id, created_at, id)
  WHERE status = 'open';

CREATE INDEX decision_records_attention_order_idx
  ON decision_records (org_id, created_at DESC, id)
  WHERE status = 'proposed'
     OR outcome_status IN ('pending', 'mixed', 'failed');

-- Execution-relationship proposals repeatedly recheck current support/rejection and target-project
-- scope while paging Today. Keep those live checks indexed rather than snapshotting their result.
CREATE INDEX execution_graph_identity_status_idx
  ON execution_graph_relationships (org_id, identity_key, status);

CREATE INDEX execution_graph_current_target_idx
  ON execution_graph_relationships (org_id, target_project_id, id)
  WHERE currently_observed;
