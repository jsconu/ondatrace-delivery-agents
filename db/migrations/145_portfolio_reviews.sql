-- A review is prepared once, inspected, then explicitly published by its preparer.
-- Content and revision metadata cannot be rewritten; a correction prepares another revision.
CREATE TABLE portfolio_review_series (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  period_start date NOT NULL,
  period_end date NOT NULL,
  UNIQUE(org_id,period_start,period_end),
  UNIQUE(org_id,id,period_start,period_end),
  CHECK (period_end>=period_start AND period_end-period_start<=31)
);
CREATE TABLE portfolio_review_revisions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL,
  series_id uuid NOT NULL,
  period_start date NOT NULL,
  period_end date NOT NULL,
  revision integer NOT NULL CHECK (revision>0),
  title text NOT NULL CHECK (length(title) BETWEEN 1 AND 180),
  -- Audit identities survive account removal; they do not grant access.
  prepared_by uuid NOT NULL,
  prepared_by_label text NOT NULL,
  prepare_request_id uuid NOT NULL,
  prepared_at timestamptz NOT NULL,
  snapshot jsonb NOT NULL,
  snapshot_hash text NOT NULL CHECK (length(snapshot_hash)=64),
  published_at timestamptz,
  published_by uuid,
  publish_request_id uuid,
  UNIQUE(series_id,revision),
  UNIQUE(org_id,prepared_by,prepare_request_id),
  FOREIGN KEY(org_id,series_id,period_start,period_end)
    REFERENCES portfolio_review_series(org_id,id,period_start,period_end) ON DELETE CASCADE,
  CHECK ((published_at IS NULL AND published_by IS NULL AND publish_request_id IS NULL)
    OR (published_at IS NOT NULL AND published_by IS NOT NULL AND published_by=prepared_by
        AND publish_request_id IS NOT NULL AND published_at>=prepared_at))
);
CREATE INDEX portfolio_review_listing ON portfolio_review_revisions(org_id,prepared_at DESC,id DESC);

CREATE FUNCTION protect_portfolio_review_revision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (to_jsonb(NEW)-ARRAY['published_at','published_by','publish_request_id'])
      IS DISTINCT FROM (to_jsonb(OLD)-ARRAY['published_at','published_by','publish_request_id']) THEN
    RAISE EXCEPTION 'review content is frozen; prepare a new revision';
  END IF;
  IF OLD.published_at IS NOT NULL AND NEW IS DISTINCT FROM OLD THEN
    RAISE EXCEPTION 'published review metadata is immutable';
  END IF;
  IF OLD.published_at IS NULL AND NEW.published_at IS NULL AND NEW IS DISTINCT FROM OLD THEN
    RAISE EXCEPTION 'a draft may only be published';
  END IF;
  RETURN NEW;
END;
$$;
CREATE TRIGGER portfolio_review_frozen BEFORE UPDATE ON portfolio_review_revisions
  FOR EACH ROW EXECUTE FUNCTION protect_portfolio_review_revision();

ALTER TABLE resource_access_events DROP CONSTRAINT resource_access_events_object_type_check;
ALTER TABLE resource_access_events ADD CONSTRAINT resource_access_events_object_type_check
  CHECK (object_type IN ('project','portfolio','retrospective','portfolio_review'));
