-- Content-free invalidation, maintained in the same transaction as the change.
-- No source text or user-derived facts are cached in this table.
CREATE INDEX portfolio_fact_history_key ON portfolio_facts(org_id,audience,fact_key,first_noted_at DESC);

CREATE TABLE reasoning_revisions (
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  bucket smallint NOT NULL CHECK (bucket BETWEEN 0 AND 1023),
  revision bigint NOT NULL DEFAULT 0,
  last_transaction bigint NOT NULL DEFAULT 0,
  last_other_revision bigint NOT NULL DEFAULT 0,
  PRIMARY KEY (org_id,bucket)
);
INSERT INTO reasoning_revisions(org_id,bucket) SELECT id,0 FROM orgs;

CREATE FUNCTION bump_reasoning_revision() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  payload jsonb;
  prior jsonb;
  oid uuid;
  affected uuid[] := '{}';
BEGIN
  IF TG_OP = 'UPDATE' AND NEW IS NOT DISTINCT FROM OLD THEN RETURN NULL; END IF;
  IF TG_OP <> 'DELETE' THEN payload := to_jsonb(NEW); END IF;
  IF TG_OP <> 'INSERT' THEN prior := to_jsonb(OLD); END IF;
  FOR payload IN SELECT value FROM jsonb_array_elements(jsonb_build_array(payload, prior)) WHERE value <> 'null'::jsonb LOOP
    oid := NULL;
    IF TG_TABLE_NAME = 'orgs' THEN
      oid := (payload->>'id')::uuid;
    ELSIF payload ? 'org_id' THEN
      oid := (payload->>'org_id')::uuid;
    ELSIF payload ? 'project_id' THEN
      SELECT org_id INTO oid FROM projects WHERE id = (payload->>'project_id')::uuid;
    ELSIF payload ? 'task_id' THEN
      SELECT p.org_id INTO oid FROM tasks t JOIN projects p ON p.id=t.project_id WHERE t.id=(payload->>'task_id')::uuid;
    ELSIF TG_TABLE_NAME = 'users' THEN
      affected := affected || ARRAY(SELECT org_id FROM user_orgs WHERE user_id=(payload->>'id')::uuid);
      CONTINUE;
    ELSE
      -- Explicit dependencies without an org locator invalidate conservatively.
      affected := affected || ARRAY(SELECT id FROM orgs);
      CONTINUE;
    END IF;
    IF oid IS NOT NULL THEN affected := array_append(affected, oid); END IF;
  END LOOP;
  FOR oid IN SELECT DISTINCT x FROM unnest(affected) x ORDER BY x LOOP
    -- Different transactions normally write different bounded buckets. Do not
    -- serialize all source ingesters and AI workers on one organization row.
    INSERT INTO reasoning_revisions(org_id,bucket,revision,last_transaction,last_other_revision)
      SELECT id,(txid_current() % 1024)::smallint,1,txid_current(),0 FROM orgs WHERE id=oid
      ON CONFLICT(org_id,bucket) DO UPDATE SET
        last_other_revision=CASE WHEN reasoning_revisions.last_transaction=txid_current()
          THEN reasoning_revisions.last_other_revision ELSE reasoning_revisions.revision END,
        revision=reasoning_revisions.revision+1,last_transaction=txid_current();
  END LOOP;
  RETURN NULL;
END $$;

DO $$ DECLARE name text; BEGIN
  FOREACH name IN ARRAY ARRAY[
    'orgs','users','user_orgs','projects','project_members','inbox_messages','source_access_grants',
    'project_evidence_links','tasks','task_sources','task_dependencies','meeting_records',
    'state_change_proposals','decision_records','portfolio_findings','portfolio_facts','evidence_claims',
    'contradiction_records','project_relationships','execution_graph_relationships','risk_register','issue_log',
    'longitudinal_memory_reviews','longitudinal_personal_lesson_reviews','follow_up_reviews',
    'risk_issue_mitigation_history','longitudinal_risk_events',
    'resource_allocations','time_entries','expense_entries','result_feedback','attention_feedback',
    'attention_snoozes','project_milestones'
  ] LOOP
    IF to_regclass(name) IS NOT NULL THEN
      EXECUTE format('CREATE TRIGGER reasoning_revision AFTER INSERT OR UPDATE OR DELETE ON %I FOR EACH ROW EXECUTE FUNCTION bump_reasoning_revision()', name);
    END IF;
  END LOOP;
END $$;
