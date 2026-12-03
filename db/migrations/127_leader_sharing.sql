-- Pilot spec (docs/pilot-spec.md, "What reaches the leader"): leaders see takeaways, never quotes,
-- from a project manager's own email and meetings when the PM's choice for that kind of source allows
-- it (pmo_agents/leader_sharing.py). Defaults to sharing automatically; a PM can switch a kind to
-- "ask me first" at any time.
ALTER TABLE user_orgs ADD COLUMN IF NOT EXISTS share_email text NOT NULL DEFAULT 'auto'
  CHECK (share_email IN ('auto', 'ask'));
ALTER TABLE user_orgs ADD COLUMN IF NOT EXISTS share_meetings text NOT NULL DEFAULT 'auto'
  CHECK (share_meetings IN ('auto', 'ask'));

-- A PM's explicit choice for one source: share its takeaways with leaders, or keep them. Overrides
-- the automatic rule either way; never widens a source's own restrictions (source_access.py).
CREATE TABLE IF NOT EXISTS source_share_decisions (
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  source_type text NOT NULL CHECK (source_type IN ('message', 'meeting')),
  source_id uuid NOT NULL,
  decision text NOT NULL CHECK (decision IN ('shared', 'kept')),
  decided_by uuid REFERENCES users(id) ON DELETE SET NULL,
  decided_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, source_type, source_id)
);

-- Review states (pilot spec, "Review states"): a leader acknowledges or escalates, either side
-- disputes or resolves a dispute. Append-only history; the latest dispute without a later resolve
-- means the item is disputed and stops counting as confirmed.
CREATE TABLE IF NOT EXISTS attention_item_actions (
  id bigserial PRIMARY KEY,
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  item_type text NOT NULL,
  item_id text NOT NULL,
  action text NOT NULL CHECK (action IN ('acknowledge', 'escalate', 'dispute', 'resolve_dispute')),
  reason text,
  actor_user_id uuid REFERENCES users(id) ON DELETE SET NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS attention_item_actions_item_idx ON attention_item_actions (org_id, item_type, item_id, id);
