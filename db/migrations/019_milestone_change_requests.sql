CREATE TABLE milestone_change_requests (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  milestone_id uuid NOT NULL REFERENCES project_milestones(id) ON DELETE CASCADE,
  backlog_item_id uuid REFERENCES backlog_items(id) ON DELETE CASCADE,  -- NULL for a brand-new item
  change_type text NOT NULL CHECK (change_type IN ('new_item', 'update')),
  proposed_data jsonb NOT NULL,  -- the raw create_or_update_item tool_input, replayed on approval
  rationale text NOT NULL,
  status text NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending', 'approved', 'rejected')),
  reviewed_by text,
  reviewed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON milestone_change_requests(project_id);
-- At most one open request per (existing item, milestone) -- mirrors task_update_log's own
-- per-(task,field) dedup. Deliberately does NOT dedup brand-new-item proposals (backlog_item_id
-- IS NULL rows are excluded by the partial predicate, and Postgres never treats two NULLs as
-- equal for a unique index anyway) -- a documented, accepted v1 gap: a human just rejects a stray
-- duplicate new-item suggestion rather than the system silently merging two different requests.
CREATE UNIQUE INDEX milestone_change_requests_pending_uidx
  ON milestone_change_requests(backlog_item_id, milestone_id) WHERE status = 'pending' AND backlog_item_id IS NOT NULL;
