-- 073_agent_memories.sql
-- (Written as 056 on its branch, where that number was later taken; IF NOT EXISTS so it's safe to re-run.)
-- Lightweight long-term memory for agents: short standalone statements (a lesson from a closed
-- project's retrospective, a user's or org's stated preference, a durable fact about the org) that
-- get injected into agent prompts. Deliberately NOT a copy of structured data -- projects, risks,
-- statuses stay in their own tables; this holds only what has no other home. No embeddings (see
-- similarity.py's "no embeddings infra" note): recall is scope + kind filtering plus lexical
-- ranking. The kinds line up with Hindsight's fact/experience/observation split so a later move to
-- a real memory service would be an export, not a redesign.
--
-- Only status = 'active' rows ever reach a prompt. Anything that came out of a model (a
-- retrospective's lessons, an agent's inference) lands as 'proposed' and needs an Owner to approve
-- it first -- a memory is re-injected into every future run, so an unreviewed one is a stored
-- prompt-injection vector, not just a one-off bad output.

CREATE TABLE IF NOT EXISTS agent_memories (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  -- Scope: both NULL = org-wide. user_id set = that user's own memory. project_id set = relevant to
  -- that one project only. Recall always filters by org_id first, whatever the scope.
  user_id uuid REFERENCES users(id) ON DELETE CASCADE,
  project_id uuid REFERENCES projects(id) ON DELETE CASCADE,
  kind text NOT NULL CHECK (kind IN (
    'preference',   -- how a user/org wants things done ("status reports: bullets, no RAG colors")
    'lesson',       -- learned from experience, usually a retrospective ("vendor migrations slip at UAT")
    'fact'          -- durable context ("finance freezes budgets every December")
  )),
  content text NOT NULL CHECK (length(btrim(content)) BETWEEN 1 AND 500),
  tags text[] NOT NULL DEFAULT '{}',
  -- Provenance: every memory says where it came from, so a bad one can be traced back and removed.
  source text NOT NULL CHECK (source IN ('user_stated', 'retrospective', 'agent_inferred', 'manual')),
  source_ref uuid,                      -- e.g. the project_retrospectives row a lesson came from
  status text NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed', 'active', 'archived')),
  created_by uuid REFERENCES users(id) ON DELETE SET NULL,
  reviewed_by uuid REFERENCES users(id) ON DELETE SET NULL,
  reviewed_at timestamptz,
  last_recalled_at timestamptz,
  recall_count integer NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS agent_memories_org_status_kind_idx ON agent_memories(org_id, status, kind);
CREATE INDEX IF NOT EXISTS agent_memories_org_user_idx ON agent_memories(org_id, user_id) WHERE user_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS agent_memories_org_project_idx ON agent_memories(org_id, project_id) WHERE project_id IS NOT NULL;
