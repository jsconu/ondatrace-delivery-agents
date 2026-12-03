-- 026_target_completion_date.sql
-- Closes a gap from Intake's charter: target_completion_date was added to CharterState and the
-- question tree (a direct "what's the target completion/launch date" question, since the
-- schedule section previously only asked a soft, easily-skipped per-milestone question) but was
-- never persisted anywhere outside intake_sessions.extracted_state -- the finalized charter
-- summary could show it, but nothing else in the app could read it. free-text, not `date`,
-- mirroring budget_estimate's exact reasoning: the question deliberately accepts "a specific
-- month or quarter" as a good-enough answer, which doesn't parse as a SQL date.

ALTER TABLE projects ADD COLUMN target_completion_date text;
