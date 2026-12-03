-- Website visit counts for ondatrace.com and the public app pages (signup, sign in), without cookies.
-- A visitor is a daily code: a hash of a random salt for the day, the IP address and the browser string.
-- The salt is deleted after two days, so a code can't be traced back to an address afterwards.
-- No IP address, full referrer URL or query string is stored. Production migrations are run by hand.
CREATE TABLE IF NOT EXISTS site_visits (
  id bigserial PRIMARY KEY,
  visited_at timestamptz NOT NULL DEFAULT now(),
  site text NOT NULL CHECK (site IN ('home', 'app')),
  event text NOT NULL DEFAULT 'view',
  path text NOT NULL,
  visitor text NOT NULL,
  referrer_host text,
  utm_source text,
  utm_medium text,
  utm_campaign text,
  ref text,
  device text,
  detail text
);
CREATE INDEX IF NOT EXISTS site_visits_visited_at_idx ON site_visits (visited_at);
CREATE INDEX IF NOT EXISTS site_visits_visitor_idx ON site_visits (visitor, visited_at);

CREATE TABLE IF NOT EXISTS site_visit_salts (
  day date PRIMARY KEY,
  salt text NOT NULL
);
