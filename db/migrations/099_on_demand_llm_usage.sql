-- 099_on_demand_llm_usage.sql
-- AI calls made while someone uses the website (Intake, Help, reports, Today actions), totalled per
-- org per day. Background jobs already record theirs in job_runs.result->'llm'; together they give
-- the operator each org's real AI cost.

CREATE TABLE IF NOT EXISTS on_demand_llm_usage (
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  day date NOT NULL,
  calls integer NOT NULL DEFAULT 0,
  input_tokens bigint NOT NULL DEFAULT 0,
  output_tokens bigint NOT NULL DEFAULT 0,
  PRIMARY KEY (org_id, day)
);
