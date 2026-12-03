-- The pilot's time check (pmo_agents/pilot_time.py, docs/pilot-spec.md "net time saved"): each
-- person's answers at the baseline, week 4 and week 8. Hours per week; a missing answer means
-- "rather not say", never zero.
CREATE TABLE IF NOT EXISTS pilot_time_checks (
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  checkpoint text NOT NULL CHECK (checkpoint IN ('baseline', 'week4', 'week8')),
  answers jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, user_id, checkpoint)
);
