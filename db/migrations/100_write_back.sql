-- 100_write_back.sql
-- Writing approved changes back to a customer's own tools (pmo_agents/write_back.py).
--
-- write_back_settings: whether an org allows Ondatrace to change records in one tool. Off unless a row
-- says otherwise, so nothing is ever written to a tool nobody switched on.
--
-- outbound_changes: one row per approved change to one field of one record in an outside tool, with
-- the value it replaced (for undo), who approved it and what happened. A change is only ever written
-- with the approver's own connection.

CREATE TABLE IF NOT EXISTS write_back_settings (
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  tool text NOT NULL,
  enabled boolean NOT NULL DEFAULT false,
  changed_by uuid REFERENCES users(id) ON DELETE SET NULL,
  changed_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, tool)
);

CREATE TABLE IF NOT EXISTS outbound_changes (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  connector_id uuid REFERENCES org_connectors(id) ON DELETE SET NULL,
  tool text NOT NULL,
  record_kind text NOT NULL,
  record_id text NOT NULL,
  field text NOT NULL,
  old_value jsonb,
  new_value jsonb,
  note text,
  proposal_id uuid REFERENCES state_change_proposals(id) ON DELETE SET NULL,
  approved_by uuid REFERENCES users(id) ON DELETE SET NULL,
  status text NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending', 'applied', 'stale', 'failed', 'reverted')),
  error text,
  attempts integer NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT now(),
  applied_at timestamptz,
  reverted_at timestamptz,
  reverted_by uuid REFERENCES users(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS outbound_changes_record_idx
  ON outbound_changes (org_id, tool, record_kind, record_id, created_at DESC);

-- One approved proposal changes a given field of a given record at most once.
CREATE UNIQUE INDEX IF NOT EXISTS outbound_changes_proposal_once
  ON outbound_changes (proposal_id, tool, record_kind, record_id, field) WHERE proposal_id IS NOT NULL;
