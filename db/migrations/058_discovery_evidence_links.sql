-- 058_discovery_evidence_links.sql
-- Preserve the source evidence that caused Nopmo to construct a project from messy work.
-- Project creation should not sever the chain back to the signals that justified the structure.

CREATE TABLE project_evidence_links (
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  inbox_message_id uuid NOT NULL REFERENCES inbox_messages(id) ON DELETE CASCADE,
  link_type text NOT NULL DEFAULT 'discovery'
    CHECK (link_type IN ('discovery', 'identity', 'relationship')),
  confidence numeric NOT NULL DEFAULT 0.50
    CHECK (confidence >= 0 AND confidence <= 1),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (project_id, inbox_message_id, link_type)
);
CREATE INDEX project_evidence_links_project_idx ON project_evidence_links(project_id);
CREATE INDEX project_evidence_links_message_idx ON project_evidence_links(inbox_message_id);
