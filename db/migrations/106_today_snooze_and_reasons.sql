-- 106_today_snooze_and_reasons.sql
-- Today, for design-partner pilots:
-- 1. A person can snooze an item off their own Today until a date. It stays open, and everyone else
--    still sees it; it comes back on its own. Critical items can't be snoozed (enforced in code).
-- 2. "Something wrong with this?" gets reasons that say what to adjust: wrong project, already
--    handled, right but not a priority.
CREATE TABLE IF NOT EXISTS attention_snoozes (
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  item_type text NOT NULL CHECK (item_type IN ('finding', 'proposal', 'decision')),
  item_id uuid NOT NULL,
  snoozed_until timestamptz NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, user_id, item_type, item_id)
);

ALTER TABLE result_feedback DROP CONSTRAINT IF EXISTS result_feedback_reason_check;
ALTER TABLE result_feedback ADD CONSTRAINT result_feedback_reason_check CHECK (reason IN (
  'wrong', 'wrong_project', 'already_handled', 'not_a_priority', 'not_relevant', 'missing_context', 'other'));
