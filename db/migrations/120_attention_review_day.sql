-- Split from PR #50's revised migration 119: production had already applied the earlier 119,
-- so these additions run as their own migration.
-- Freeze the intended review day for new items prepared by a scheduled evening
-- batch. Existing rows and manual/morning/continuous work keep their first-seen
-- date. Re-observation and schedule changes must not make old concerns look new.
ALTER TABLE portfolio_findings ADD COLUMN today_review_on date;
ALTER TABLE state_change_proposals ADD COLUMN today_review_on date;
ALTER TABLE decision_records ADD COLUMN today_review_on date;

CREATE FUNCTION assign_attention_review_day() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  local_opened timestamp;
  evening_time time;
  created_moment timestamptz;
BEGIN
  IF NEW.today_review_on IS NOT NULL THEN
    RETURN NEW;
  END IF;
  -- The column's now() default is the transaction start, which can precede
  -- opening this window. Use the actual insert time for default-created rows.
  -- Explicit historical timestamps keep their original value.
  created_moment := CASE WHEN NEW.created_at = transaction_timestamp()
    THEN clock_timestamp() ELSE NEW.created_at END;
  SELECT w.opened_at AT TIME ZONE COALESCE(o.timezone, 'UTC'), o.analysis_time
    INTO local_opened, evening_time
    FROM analysis_windows w JOIN orgs o ON o.id = w.org_id
    WHERE w.org_id = NEW.org_id AND w.closed_at IS NULL AND w.kind = 'scheduled'
      AND o.analysis_mode IN ('daily', 'twice_daily')
      AND created_moment >= w.opened_at
      AND created_moment < w.opened_at + interval '3 hours';
  IF local_opened::time >= evening_time THEN
    NEW.today_review_on := local_opened::date + 1;
  END IF;
  RETURN NEW;
END;
$$;
CREATE TRIGGER finding_review_day BEFORE INSERT ON portfolio_findings
  FOR EACH ROW EXECUTE FUNCTION assign_attention_review_day();
CREATE TRIGGER proposal_review_day BEFORE INSERT ON state_change_proposals
  FOR EACH ROW EXECUTE FUNCTION assign_attention_review_day();
CREATE TRIGGER decision_review_day BEFORE INSERT ON decision_records
  FOR EACH ROW EXECUTE FUNCTION assign_attention_review_day();
