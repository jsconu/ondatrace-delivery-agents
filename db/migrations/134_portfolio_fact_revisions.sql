-- Transactional history of inferred facts, not a second source of Verified State.
CREATE TABLE portfolio_fact_revisions (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  fact_id uuid NOT NULL REFERENCES portfolio_facts(id) ON DELETE CASCADE,
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  event text NOT NULL CHECK (event IN ('snapshot', 'created', 'changed', 'retired')),
  snapshot jsonb NOT NULL,
  source_versions jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX portfolio_fact_revisions_lookup ON portfolio_fact_revisions(org_id,fact_id,id);

CREATE FUNCTION record_portfolio_fact_revision() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE versions jsonb;
BEGIN
  -- Recalling/confirming an unchanged statement does not create history.
  IF TG_OP='UPDATE' AND
     (NEW.statement,NEW.kind,NEW.project_ids,NEW.evidence_refs,NEW.status,NEW.retired_reason)
     IS NOT DISTINCT FROM
     (OLD.statement,OLD.kind,OLD.project_ids,OLD.evidence_refs,OLD.status,OLD.retired_reason)
  THEN RETURN NULL; END IF;
  SELECT COALESCE(jsonb_object_agg(m.id::text,md5(m.body)), '{}'::jsonb) INTO versions
    FROM inbox_messages m WHERE m.org_id=NEW.org_id AND m.id::text IN
      (SELECT COALESCE(r->>'inbox_message_id',r->>'message_id')
       FROM jsonb_array_elements(NEW.evidence_refs) r);
  INSERT INTO portfolio_fact_revisions(fact_id,org_id,event,snapshot,source_versions)
    VALUES(NEW.id,NEW.org_id,
      CASE WHEN TG_OP='INSERT' THEN 'created' WHEN NEW.status='retired' THEN 'retired' ELSE 'changed' END,
      to_jsonb(NEW),versions);
  RETURN NULL;
END $$;
CREATE TRIGGER portfolio_fact_revision AFTER INSERT OR UPDATE ON portfolio_facts
  FOR EACH ROW EXECUTE FUNCTION record_portfolio_fact_revision();

-- Only the present snapshot is known; do not invent previous observations.
INSERT INTO portfolio_fact_revisions(fact_id,org_id,event,snapshot,source_versions)
  SELECT f.id,f.org_id,'snapshot',to_jsonb(f),COALESCE((
    SELECT jsonb_object_agg(m.id::text,md5(m.body)) FROM inbox_messages m
    WHERE m.org_id=f.org_id AND m.id::text IN
      (SELECT COALESCE(r->>'inbox_message_id',r->>'message_id') FROM jsonb_array_elements(f.evidence_refs) r)
  ),'{}'::jsonb) FROM portfolio_facts f;

-- Erasure also removes derived revision text that depended on the erased source.
CREATE FUNCTION erase_portfolio_fact_revisions() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  DELETE FROM portfolio_fact_revisions WHERE org_id=OLD.org_id AND
    (source_versions ? OLD.id::text OR snapshot->'evidence_refs' @> jsonb_build_array(jsonb_build_object('inbox_message_id',OLD.id::text))
      OR snapshot->'evidence_refs' @> jsonb_build_array(jsonb_build_object('message_id',OLD.id::text)));
  RETURN NULL;
END $$;
CREATE TRIGGER erase_fact_revisions AFTER DELETE ON inbox_messages
  FOR EACH ROW EXECUTE FUNCTION erase_portfolio_fact_revisions();
CREATE TRIGGER erase_deleted_fact_revisions AFTER UPDATE OF source_state ON inbox_messages
  FOR EACH ROW WHEN (NEW.source_state='deleted') EXECUTE FUNCTION erase_portfolio_fact_revisions();
DELETE FROM portfolio_fact_revisions r USING inbox_messages m
  WHERE m.org_id=r.org_id AND m.source_state='deleted' AND r.source_versions ? m.id::text;
