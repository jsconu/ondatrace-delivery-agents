-- 057_project_aliases.sql
-- Human-confirmed names observed across source systems. These let Nopmo remember that multiple
-- messy labels refer to the same project without requiring teams to rename their source tools.

CREATE TABLE project_aliases (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  alias text NOT NULL,
  normalized_alias text NOT NULL,
  source text NOT NULL DEFAULT 'discovery_review',
  confidence numeric NOT NULL DEFAULT 1.0
    CHECK (confidence >= 0 AND confidence <= 1),
  verified_by text,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX project_aliases_project_alias_uidx
  ON project_aliases(org_id, project_id, alias);
CREATE INDEX project_aliases_org_normalized_idx
  ON project_aliases(org_id, normalized_alias);
CREATE INDEX project_aliases_project_idx ON project_aliases(project_id);
