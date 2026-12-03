-- 149_personal_source_orgs.sql
-- Which organization a person's own email or calendar connection is read into, for people who belong to more than
-- one. The scheduled pulls (worker/jobs.py _inbox_pull_scopes) used to skip such people entirely, because there was no
-- single organization to file their messages under. One row per connection; people in a single organization need none.
-- A choice for an organization the person has since left is ignored (the worker joins on current membership).

CREATE TABLE personal_source_orgs (
  connection_kind text NOT NULL CHECK (connection_kind IN ('email', 'calendar')),
  connection_id uuid NOT NULL,
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  chosen_by uuid REFERENCES users(id) ON DELETE SET NULL,
  chosen_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (connection_kind, connection_id)
);
