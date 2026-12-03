-- 002_backlog_priority_history.sql
-- Backlog/BA Agent needs two things not derivable from the existing schema:
-- 1. priority_rank_previous: to show "moved up because X" on a grooming run, we need the prior
--    rank, not just the current one.
-- 2. stale_cycle_count: staleness can't use updated_at, since grooming's own writes touch it every
--    cycle (which would make every item look "fresh" every time).

ALTER TABLE backlog_items ADD COLUMN priority_rank_previous integer;
ALTER TABLE backlog_items ADD COLUMN stale_cycle_count integer NOT NULL DEFAULT 0;
