-- 096_semantic_budget_constraint.sql
-- Compare explicit budget estimates with an explicit approved budget without choosing either as truth.

ALTER TABLE contradiction_records
  DROP CONSTRAINT contradiction_records_conflict_type_check;

ALTER TABLE contradiction_records
  ADD CONSTRAINT contradiction_records_conflict_type_check
  CHECK (conflict_type IN (
    'value',
    'delivery_commitment',
    'resource_capacity',
    'schedule_order',
    'commitment_plan_gap',
    'budget_constraint'
  ));
