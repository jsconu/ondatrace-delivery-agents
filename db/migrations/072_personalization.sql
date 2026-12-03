-- 072_personalization.sql
-- (Written as 069 on its branch; IF NOT EXISTS because a database may have run it under that number.)
-- Let people shape coaching and industry watch, on top of what Ondatrace sets up for them.
--
-- coaching_settings: one person's own choices -- the role level they're coached against, up to two
-- focus areas, and their company's review guidelines or competency framework (text extracted from
-- an upload or pasted). Private to that person, like their coaching.
--
-- industry_watch_profiles.kind_weights: how much of each section of the brief the org wants,
-- {"security": "more", "market": "less"}; a kind that isn't listed is normal.

CREATE TABLE IF NOT EXISTS coaching_settings (
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  role_level text,
  focus text[] NOT NULL DEFAULT '{}',
  guidelines text,
  guidelines_name text,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, org_id)
);

ALTER TABLE industry_watch_profiles ADD COLUMN IF NOT EXISTS kind_weights jsonb NOT NULL DEFAULT '{}'::jsonb;
