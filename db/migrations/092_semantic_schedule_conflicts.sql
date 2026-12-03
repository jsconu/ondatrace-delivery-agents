-- 092_semantic_schedule_conflicts.sql
-- Extend the normalized contradiction taxonomy with deterministic schedule constraints.
-- These remain reviewable evidence conflicts; they do not authorize project/task writes.

ALTER TABLE contradiction_records
  DROP CONSTRAINT contradiction_records_conflict_type_check;

ALTER TABLE contradiction_records
  ADD CONSTRAINT contradiction_records_conflict_type_check
  CHECK (conflict_type IN (
    'value',
    'delivery_commitment',
    'resource_capacity',
    'schedule_order',
    'commitment_plan_gap'
  ));
