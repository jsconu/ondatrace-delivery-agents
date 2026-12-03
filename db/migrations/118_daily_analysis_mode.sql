-- Scheduled analysis: the paid AI pipeline (message classification, meeting processing, project and
-- portfolio cycles, portfolio reasoning) runs inside an analysis window -- at the org's analysis
-- time(s), or when someone asks for a refresh -- instead of all day. Syncing and the checks that
-- cost nothing keep running throughout the day. 'continuous' keeps the earlier every-30-minutes
-- behavior. Admins choose the mode and whether members may ask for refreshes themselves.
ALTER TABLE orgs
    ADD COLUMN analysis_mode text NOT NULL DEFAULT 'daily'
        CHECK (analysis_mode IN ('daily', 'twice_daily', 'continuous')),
    ADD COLUMN analysis_time time NOT NULL DEFAULT '17:00',
    ADD COLUMN analysis_morning_time time NOT NULL DEFAULT '07:00',
    ADD COLUMN member_refresh_enabled boolean NOT NULL DEFAULT false;

CREATE TABLE analysis_windows (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    kind text NOT NULL CHECK (kind IN ('scheduled', 'refresh')),
    opened_at timestamptz NOT NULL DEFAULT now(),
    closed_at timestamptz,
    close_reason text,
    requested_by uuid REFERENCES users(id) ON DELETE SET NULL,
    -- what the person saw before asking for a refresh: {"low_usd", "high_usd", "calls", ...}
    estimate jsonb
);
-- At most one open window per org: a second refresh while one is running joins it.
CREATE UNIQUE INDEX analysis_windows_one_open ON analysis_windows (org_id) WHERE closed_at IS NULL;
CREATE INDEX analysis_windows_org_recent ON analysis_windows (org_id, opened_at DESC);
