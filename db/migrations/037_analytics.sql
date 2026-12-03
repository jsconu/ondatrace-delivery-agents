-- Usage tracking (page views + time-per-page only -- no client-side click tracking, per the
-- user's own confirmed scope). Default ON ("default yes to share usage data... opt out if they
-- want"): analytics_opt_out defaults false, toggled via a footer form
-- (webapp/routes/analytics_optout.py) tied to the account, not a client cookie, since tracking
-- itself happens server-side and needs to follow the user across devices.
ALTER TABLE users ADD COLUMN analytics_opt_out boolean NOT NULL DEFAULT false;

-- duration_seconds is filled in retroactively by the NEXT page view (see
-- pmo_agents/analytics/tools.py::record_page_view) -- the very last page a user visits in a
-- session never gets a closed-out duration, a real limitation of a no-JS approach (no unload/
-- beacon signal), documented there rather than solved with new client-side code.
--
-- org_id is plain text, deliberately NOT a uuid/FK -- it's parsed straight out of the request
-- path (org_id_from_path), a real user-facing URL a person can mistype or hand-edit; a uuid
-- column would make a single bad URL fail the whole INSERT (and, unlike a route's own org_id
-- path param, this is fire-and-forget tracking with no user-visible error to surface it through).
-- Mirrors this codebase's own established pattern for other loosely-derived identifiers, e.g.
-- connectors' external_source.
CREATE TABLE page_views (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  org_id text,
  path text NOT NULL,
  viewed_at timestamptz NOT NULL DEFAULT now(),
  duration_seconds numeric
);
CREATE INDEX ON page_views(user_id);
CREATE INDEX ON page_views(viewed_at);
