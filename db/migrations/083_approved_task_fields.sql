-- Exact task authority lookups during source refresh; observations remain independent.
CREATE INDEX decision_records_active_task_fields_idx ON decision_records
  (org_id, project_id, (applied_change->>'target_id'))
  WHERE status = 'active' AND applied_change->>'target_type' = 'task';
