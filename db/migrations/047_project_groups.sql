-- Lightweight, org-scoped project grouping ("Groups" in the UI) -- a project can belong to
-- multiple groups at once (many-to-many), purely for organizing/filtering the Projects list.
-- Deliberately NOT a tenant boundary -- Organizations stay the real billing/entitlement scope;
-- this is just a convenience layer for regrouping projects that already belong to one org.
CREATE TABLE project_groups (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  name text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON project_groups(org_id);
-- Case-insensitive uniqueness per org -- "Marketing" and "marketing" are the same group.
CREATE UNIQUE INDEX project_groups_org_name_uidx ON project_groups(org_id, lower(name));

CREATE TABLE project_group_memberships (
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  group_id uuid NOT NULL REFERENCES project_groups(id) ON DELETE CASCADE,
  PRIMARY KEY (project_id, group_id)
);
CREATE INDEX ON project_group_memberships(group_id);
