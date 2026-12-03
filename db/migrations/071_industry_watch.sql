-- 071_industry_watch.sql
-- (Written as 068 on its branch; IF NOT EXISTS because a database may have run it under that number.)
-- Industry watch (pmo_agents/industry_watch/): research on news, regulation, vendors, competitors and
-- security alerts that affect an organization's own projects. On Today each item appears inside the
-- project's own suggestion as the outside factor behind it ("A new rule requires multi-factor sign-in
-- from March, so Portal 2.0's SSO work has to include it"); it explains, the suggestion acts.
--
-- Off until an Owner turns it on: it searches the web on the org's behalf (a billed search per
-- query) using the profile below.

CREATE TABLE IF NOT EXISTS industry_watch_profiles (
  org_id uuid PRIMARY KEY REFERENCES orgs(id) ON DELETE CASCADE,
  enabled boolean NOT NULL DEFAULT false,
  industry text,
  customers text,
  vendors text,
  competitors text,
  topics text,
  regions text,
  last_run_at timestamptz,
  updated_at timestamptz NOT NULL DEFAULT now()
);

-- One row per source article. Summaries are written in Ondatrace's own words with a link to the
-- source; article text is never stored.
CREATE TABLE IF NOT EXISTS industry_items (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  url text NOT NULL,
  title text NOT NULL,
  source_name text,
  published text,
  kind text NOT NULL CHECK (kind IN ('regulation', 'vendor', 'security', 'market', 'competitor', 'customer', 'other')),
  urgency text NOT NULL CHECK (urgency IN ('act', 'watch')),
  summary text NOT NULL,
  why_it_matters text NOT NULL,
  suggested_action text NOT NULL,
  influence text NOT NULL,            -- how this outside change bears on the project's current work
  people_side jsonb NOT NULL DEFAULT '[]'::jsonb,
  project_ids uuid[] NOT NULL DEFAULT '{}',
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done', 'dismissed')),
  found_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, url)
);
CREATE INDEX IF NOT EXISTS industry_items_org_open_idx ON industry_items (org_id, status, found_at DESC);
