ALTER TABLE projects ADD COLUMN budget_amount numeric;  -- nullable; a real numeric cap, separate
                                                          -- from Intake's unstructured budget_estimate

CREATE TABLE expense_entries (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  description text NOT NULL,
  amount numeric NOT NULL CHECK (amount > 0),
  entry_date date NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON expense_entries(project_id);
