-- Durable facts the portfolio reasoning pass remembers (pmo_agents/portfolio_reasoning.py): dependencies,
-- commitments, assignments and date changes it read in evidence, so a week-2 fact is in front of it in
-- week 10 after the evidence has aged out of its window. Numbered 113 to stay clear of 111/112 on open
-- branches. Per audience like insights; never shown to people directly; every fact rests on evidence
-- and is retired when that evidence is withdrawn, or edited/deleted with nothing left.
CREATE TABLE portfolio_facts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  audience text NOT NULL,
  fact_key text NOT NULL,
  kind text NOT NULL CHECK (kind IN ('dependency', 'commitment', 'assignment', 'date', 'change', 'other')),
  statement text NOT NULL,
  project_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
  evidence_refs jsonb NOT NULL DEFAULT '[]'::jsonb,
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'retired')),
  retired_reason text,
  first_noted_at timestamptz NOT NULL DEFAULT now(),
  last_confirmed_at timestamptz NOT NULL DEFAULT now(),
  retired_at timestamptz
);
CREATE UNIQUE INDEX portfolio_facts_active_key ON portfolio_facts (org_id, audience, fact_key) WHERE status = 'active';
CREATE INDEX portfolio_facts_org_active ON portfolio_facts (org_id, audience, last_confirmed_at DESC) WHERE status = 'active';
