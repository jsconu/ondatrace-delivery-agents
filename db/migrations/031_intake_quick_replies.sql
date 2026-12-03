-- 031_intake_quick_replies.sql
-- Backs the Intake conversation's clickable suggestion chips (Phase 52): an opt-in
-- offer_quick_replies tool lets the model attach up to 4 short, clickable reply options to its
-- current turn. Reset to '[]' at the start of every run_intake_turn call so a stale set from a
-- prior turn can never linger and be clicked against the wrong question.
ALTER TABLE intake_sessions ADD COLUMN quick_replies jsonb NOT NULL DEFAULT '[]'::jsonb;
