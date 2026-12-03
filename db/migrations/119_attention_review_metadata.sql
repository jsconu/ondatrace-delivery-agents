-- Operational review metadata, independent of optional pilot analytics.
-- Older reviews remain unknown; do not invent an actor or a review date.
ALTER TABLE portfolio_findings ADD COLUMN reviewed_at timestamptz,
  ADD COLUMN reviewed_by text;
-- A recorded resolution timestamp is known; other legacy review dates are not.
UPDATE portfolio_findings SET reviewed_at = resolved_at
  WHERE status = 'resolved' AND resolved_at IS NOT NULL;
CREATE INDEX findings_history_idx ON portfolio_findings(org_id, reviewed_at DESC, id)
  WHERE status <> 'open';

CREATE TABLE attention_finding_reviews (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  finding_id uuid NOT NULL REFERENCES portfolio_findings(id) ON DELETE CASCADE,
  status text NOT NULL CHECK (status IN ('open', 'acknowledged', 'resolved', 'dismissed')),
  reviewed_at timestamptz NOT NULL,
  reviewed_by text
);
CREATE INDEX finding_reviews_item_idx ON attention_finding_reviews(org_id, finding_id, id DESC);
INSERT INTO attention_finding_reviews(org_id, finding_id, status, reviewed_at, reviewed_by)
  SELECT org_id, id, status, reviewed_at, reviewed_by FROM portfolio_findings
  WHERE status <> 'open' AND reviewed_at IS NOT NULL;

-- Persist transitions even when pilot analytics are disabled or a system writer
-- changes the status. An unknown actor stays unknown, never the previous reviewer.
CREATE FUNCTION record_attention_finding_review() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.status IS DISTINCT FROM OLD.status THEN
    IF NEW.reviewed_at IS NULL OR NEW.reviewed_at IS NOT DISTINCT FROM OLD.reviewed_at THEN
      NEW.reviewed_at := clock_timestamp();
      NEW.reviewed_by := NULL;
    END IF;
    INSERT INTO attention_finding_reviews(org_id, finding_id, status, reviewed_at, reviewed_by)
      VALUES (NEW.org_id, NEW.id, NEW.status, NEW.reviewed_at, NEW.reviewed_by);
  END IF;
  RETURN NEW;
END;
$$;
CREATE TRIGGER attention_finding_review BEFORE UPDATE OF status ON portfolio_findings
  FOR EACH ROW EXECUTE FUNCTION record_attention_finding_review();
