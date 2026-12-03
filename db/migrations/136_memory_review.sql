ALTER TABLE portfolio_facts ADD COLUMN effective_from date;
ALTER TABLE portfolio_facts ADD COLUMN effective_until date;
ALTER TABLE portfolio_facts ADD COLUMN corrected_by_user_id uuid REFERENCES users(id) ON DELETE SET NULL;
ALTER TABLE portfolio_facts ADD COLUMN correction_note text;
ALTER TABLE portfolio_facts ADD CONSTRAINT fact_effective_period CHECK
  (effective_from IS NULL OR effective_until IS NULL OR effective_from <= effective_until);

CREATE OR REPLACE FUNCTION record_portfolio_fact_revision() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE versions jsonb;
BEGIN
  IF TG_OP='UPDATE' AND
     (to_jsonb(NEW)-'last_confirmed_at') IS NOT DISTINCT FROM (to_jsonb(OLD)-'last_confirmed_at')
  THEN RETURN NULL; END IF;
  SELECT COALESCE(jsonb_object_agg(m.id::text,md5(m.body)), '{}'::jsonb) INTO versions
    FROM inbox_messages m WHERE m.org_id=NEW.org_id AND m.id::text IN
      (SELECT COALESCE(r->>'inbox_message_id',r->>'message_id') FROM jsonb_array_elements(NEW.evidence_refs) r);
  INSERT INTO portfolio_fact_revisions(fact_id,org_id,event,snapshot,source_versions)
    VALUES(NEW.id,NEW.org_id,
      CASE WHEN TG_OP='INSERT' THEN 'created' WHEN NEW.status='retired' THEN 'retired' ELSE 'changed' END,
      to_jsonb(NEW),versions);
  RETURN NULL;
END $$;

CREATE INDEX memory_source_project_lookup ON project_evidence_links(inbox_message_id,project_id);
