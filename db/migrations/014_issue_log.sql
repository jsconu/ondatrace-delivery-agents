-- 014_issue_log.sql
-- PM-interview-calibrated (2026-09-01): "risk = a maybe; issue = already happened" -- these
-- should NOT be folded into one shared register, even with clear labeling. Mirrors
-- risk_register's shape closely, but swaps still_open boolean for a richer status enum plus
-- resolved_at/resolved_by/resolution_notes -- the "own ownership/closure workflow" the interview
-- asked for. status gets a real CHECK from day one (lesson already learned twice this session).

CREATE TABLE issue_log (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  issue_key text,
  issue_description text,
  category text,
  severity text,
  evidence jsonb NOT NULL DEFAULT '[]'::jsonb,
  first_detected_date date,
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved', 'wont_fix')),
  resolved_at timestamptz,
  resolved_by text,
  resolution_notes text,
  suggested_action text,
  customer_facing boolean NOT NULL DEFAULT false,
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER trg_issue_log_updated BEFORE UPDATE ON issue_log
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE UNIQUE INDEX issue_log_project_key_uidx ON issue_log(project_id, issue_key);
CREATE INDEX ON issue_log(project_id);
