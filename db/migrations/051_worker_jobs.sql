-- One row per completed background-worker job run (pmo_agents/worker). Only finished runs are
-- recorded: a run executes inside a single database transaction (see worker/runner.py), so a
-- worker killed mid-run leaves no row at all and the job simply stays due for the next tick.
CREATE TABLE job_runs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  job_name text NOT NULL,
  -- What one run of the job was scoped to: an org id, a connector id, a user-connection id, or
  -- the literal 'global'. Together with job_name this is the unit that is scheduled and locked.
  scope_key text NOT NULL,
  org_id uuid REFERENCES orgs(id) ON DELETE CASCADE,
  status text NOT NULL CHECK (status IN ('succeeded', 'failed')),
  started_at timestamptz NOT NULL,
  finished_at timestamptz NOT NULL,
  error text,
  result jsonb NOT NULL DEFAULT '{}'::jsonb
);
-- The due-check reads the newest run for one (job_name, scope_key) on every tick.
CREATE INDEX job_runs_lookup_idx ON job_runs (job_name, scope_key, started_at DESC);
CREATE INDEX job_runs_org_idx ON job_runs (org_id) WHERE org_id IS NOT NULL;
