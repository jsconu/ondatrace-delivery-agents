-- 004_risk_agent_schema.sql
-- Risk Agent needs two things:
-- 1. reopened_count on tasks -- no status-history table exists to detect "reopened" any other
--    way, and a full history table is more surface than v1 needs. The trigger hardcodes
--    done-statuses since DB triggers can't read agent_config.
-- 2. A unique index on (project_id, risk_key) -- risk_register was designed as an upsert table
--    (has risk_key, still_open, updated_at) but had no constraint enforcing upsert-by-identity.

ALTER TABLE tasks ADD COLUMN reopened_count integer NOT NULL DEFAULT 0;

CREATE FUNCTION track_task_reopen() RETURNS trigger AS $$
BEGIN
  IF OLD.status IN ('done', 'cancelled') AND NEW.status NOT IN ('done', 'cancelled') THEN
    NEW.reopened_count = OLD.reopened_count + 1;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_tasks_track_reopen BEFORE UPDATE ON tasks
  FOR EACH ROW EXECUTE FUNCTION track_task_reopen();

CREATE UNIQUE INDEX risk_register_project_key_uidx ON risk_register(project_id, risk_key);
