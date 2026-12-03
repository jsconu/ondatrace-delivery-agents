-- 013_deliverable_acceptance.sql
-- PM-interview-calibrated (2026-09-01): "project closure is a clean, binary event: all
-- deliverables formally accepted by the stakeholder" -- the most concretely buildable idea from
-- that round. "Deliverable" maps to an epic-type backlog_items row (this product's existing
-- concept for a major bundle of work), not a new table. closed_at mirrors projects' existing
-- finalized_at column for the same kind of lifecycle-transition timestamp.

ALTER TABLE backlog_items ADD COLUMN accepted_at timestamptz;
ALTER TABLE backlog_items ADD COLUMN accepted_by text;
ALTER TABLE projects ADD COLUMN closed_at timestamptz;

-- projects.status actually DOES have a CHECK constraint (001_init.sql: 'draft'/'finalized' only)
-- -- widen it the same way 007_comms_draft_rejection.sql widened comms_drafts.approval_status'.
ALTER TABLE projects DROP CONSTRAINT projects_status_check;
ALTER TABLE projects ADD CONSTRAINT projects_status_check CHECK (status IN ('draft', 'finalized', 'closed'));
