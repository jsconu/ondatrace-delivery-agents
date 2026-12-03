-- 107_tasks_missing_from_source.sql
-- A task whose source reads a complete snapshot every sync (Jira) and no longer includes it was
-- deleted or moved there. It is kept and labeled, never deleted: the schedule says "No longer in
-- Jira", and status and risk checks leave it out, so a risk resting on it moves to
-- needs_confirmation rather than being resolved. It clears if the issue comes back.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS missing_from_source_at timestamptz;
