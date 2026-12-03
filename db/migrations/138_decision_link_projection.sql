-- Incrementally maintained identifiers only. No source bodies or viewer-derived summaries.
CREATE TABLE decision_proposal_links (
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  proposal_key text NOT NULL,
  decision_id uuid NOT NULL REFERENCES decision_records(id) ON DELETE CASCADE,
  PRIMARY KEY(org_id,proposal_key,decision_id)
);
CREATE INDEX decision_proposal_links_decision ON decision_proposal_links(decision_id);
CREATE FUNCTION refresh_decision_proposal_links() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='UPDATE' AND (NEW.org_id,NEW.linked_change_proposal_ids) IS NOT DISTINCT FROM
    (OLD.org_id,OLD.linked_change_proposal_ids) THEN RETURN NULL; END IF;
  DELETE FROM decision_proposal_links WHERE decision_id=NEW.id;
  INSERT INTO decision_proposal_links(org_id,proposal_key,decision_id)
    SELECT NEW.org_id,k,NEW.id FROM unnest(decision_proposal_keys(NEW.linked_change_proposal_ids)) k
    ON CONFLICT DO NOTHING;
  RETURN NULL;
END $$;
CREATE TRIGGER decision_link_projection AFTER INSERT OR UPDATE OF org_id,linked_change_proposal_ids ON decision_records
  FOR EACH ROW EXECUTE FUNCTION refresh_decision_proposal_links();
INSERT INTO decision_proposal_links(org_id,proposal_key,decision_id)
  SELECT d.org_id,k,d.id FROM decision_records d CROSS JOIN LATERAL unnest(decision_proposal_keys(d.linked_change_proposal_ids)) k
  ON CONFLICT DO NOTHING;
ANALYZE decision_proposal_links;
