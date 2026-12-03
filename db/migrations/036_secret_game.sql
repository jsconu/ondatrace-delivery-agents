-- The hidden text-adventure easter egg (triggered by typing a randomly-rotating magic word
-- anywhere in the app -- see webapp/templating.py::_inject_secret_trigger). One row per user,
-- reused across visits; state jsonb holds the engine's room/inventory/won bookkeeping (see
-- pmo_agents/secret_game/engine.py::initial_state), transcript holds the scrollback shown to the
-- player. A user who has already won gets a freshly re-randomized playthrough (a new room-map
-- variant) the next time they trigger it -- see session.py::load_or_create -- so this table is
-- always overwritten in place, never accumulating one row per playthrough.
CREATE TABLE secret_game_sessions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  state jsonb NOT NULL DEFAULT '{}'::jsonb,
  transcript jsonb NOT NULL DEFAULT '[]'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER trg_secret_game_sessions_updated BEFORE UPDATE ON secret_game_sessions
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE UNIQUE INDEX secret_game_sessions_user_uidx ON secret_game_sessions(user_id);
