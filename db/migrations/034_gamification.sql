-- Personal-only gamification (points, levels, badges) -- confirmed with the user: no org-wide
-- leaderboard, just a per-user Ranking page. total_points is a denormalized counter (kept in sync
-- by gamification/points.py::award_points inside the same transaction as the point_events insert)
-- so the ubiquitous get_current_user query (run on every authenticated request) can read it as a
-- plain column, the same shape as the existing is_operator/role_category columns, rather than a
-- SUM(...) aggregate on every page load.
ALTER TABLE users ADD COLUMN total_points integer NOT NULL DEFAULT 0;

-- Append-only ledger, mirrors orchestration_log/task_update_log's own audit-trail convention --
-- never updated or deleted (except cascade on user deletion). total_points is always reproducible
-- by summing this table; the column above is a cache, this table is the source of truth.
CREATE TABLE point_events (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  event_type text NOT NULL,
  points integer NOT NULL,
  detail text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON point_events(user_id);

-- A small, hand-authored badge catalog (see gamification/badges.py) -- this table exists so a
-- user's earned badges are real, timestamped rows (inspectable, never recomputed from scratch),
-- not just "call a Python function and hope it's consistent."
CREATE TABLE badges (
  key text PRIMARY KEY,
  name text NOT NULL,
  description text NOT NULL,
  icon_color text NOT NULL DEFAULT '#0f766e'
);

CREATE TABLE user_badges (
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  badge_key text NOT NULL REFERENCES badges(key) ON DELETE CASCADE,
  earned_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, badge_key)
);

-- Records which theme got randomly assigned to a user at each level they've reached (Level 1 is
-- always the "robot" theme, fixed, never a row here) -- persisted so the theme is stable across
-- page loads and future logins, not reshuffled every time; see gamification/levels.py.
CREATE TABLE user_level_themes (
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  level integer NOT NULL,
  theme_key text NOT NULL,
  assigned_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, level)
);
