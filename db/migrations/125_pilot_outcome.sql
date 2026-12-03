-- The pilot's outcome (docs/implementation/pilot-scope.md, pmo_agents/pilot_setup.py): what the
-- organization is trying to achieve, who is accountable, and a few commitments that matter, set by the
-- Owner after choosing sources. {"outcome": text, "leader_user_id": uuid|null, "commitments": [text]}.
ALTER TABLE orgs ADD COLUMN IF NOT EXISTS pilot_outcome jsonb;
