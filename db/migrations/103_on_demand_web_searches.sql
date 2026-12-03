-- 103_on_demand_web_searches.sql
-- Web searches are billed per search on top of tokens ($10 per 1,000), so each org's AI cost has to
-- count them. Background jobs record theirs in job_runs.result->'llm'->'web_searches'; this is the
-- same count for calls made while someone uses the website.
ALTER TABLE on_demand_llm_usage ADD COLUMN IF NOT EXISTS web_searches integer NOT NULL DEFAULT 0;
