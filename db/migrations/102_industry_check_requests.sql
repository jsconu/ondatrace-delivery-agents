-- 102_industry_check_requests.sql
-- "Check now" on the Industry watch page used to run the whole web search inside the web request,
-- which takes one to two minutes and could hit the host's request timeout. The button now only
-- records the request here; the background worker (job industry_watch_requested) picks it up within
-- about a minute, clears it, and runs the check.
ALTER TABLE industry_watch_profiles ADD COLUMN IF NOT EXISTS check_requested_at timestamptz;
