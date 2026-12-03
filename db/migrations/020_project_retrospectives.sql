CREATE TABLE project_retrospectives (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  overview text NOT NULL,
  lessons_learned jsonb NOT NULL DEFAULT '[]'::jsonb,  -- short, specific, standalone strings --
                                                        -- per the interview's own "short and
                                                        -- specific" finding, not one long paragraph
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON project_retrospectives(project_id);
