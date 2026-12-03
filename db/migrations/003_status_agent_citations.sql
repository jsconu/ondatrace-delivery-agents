-- 003_status_agent_citations.sql
-- Status Agent needs somewhere to store the top-level "why this classification" citation list
-- when multiple rubric triggers fire at once. milestone_status/blockers/stale_items already carry
-- per-item detail, but there's nowhere for the overall classification's citation list to live.

ALTER TABLE status_reports ADD COLUMN status_citations jsonb NOT NULL DEFAULT '[]'::jsonb;
