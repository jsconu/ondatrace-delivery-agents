-- 070_coaching.sql
-- Personal coaching (pmo_agents/coaching/): a person pastes a meeting transcript, an email or a chat
-- message they took part in, and gets coaching grounded in their own words, rated against what's
-- expected of a senior project, program or delivery leader.
--
-- Private to its owner: every read is by (user_id, org_id), and nothing here is shown to managers,
-- owners, other members, Today or the MCP server.
--
-- The pasted text is never stored. A review keeps only its short verbatim quotes (moments), the
-- ratings and, for a meeting, speaking stats -- the same "discard the transcript" rule as
-- meeting_records (migration 060).
--
-- IF NOT EXISTS: written as 067 on its branch, so a database may already have run it under that number.

CREATE TABLE IF NOT EXISTS coaching_reviews (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  source_type text NOT NULL CHECK (source_type IN ('meeting', 'email', 'chat')),
  title text NOT NULL,
  speaker_name text,                       -- meeting only: how the person appears in the transcript
  summary text,
  focus text,
  ratings jsonb NOT NULL DEFAULT '{}'::jsonb,   -- {category: {"score": 1-5, "reason": "..."}}
  moments jsonb NOT NULL DEFAULT '[]'::jsonb,   -- [{category, kind, quote, context, note, try_instead, at}]
  stats jsonb,                             -- meeting only: talk share, questions, longest stretch
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS coaching_reviews_owner_idx ON coaching_reviews (user_id, org_id, created_at DESC);
