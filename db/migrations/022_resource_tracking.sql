CREATE TABLE resource_allocations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  person_name text NOT NULL,
  hours_per_week numeric NOT NULL CHECK (hours_per_week > 0),
  start_date date NOT NULL,
  end_date date,  -- NULL = ongoing/no known end
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON resource_allocations(project_id);
CREATE INDEX ON resource_allocations(person_name);

CREATE TABLE time_entries (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  person_name text NOT NULL,
  hours numeric NOT NULL CHECK (hours > 0),
  entry_date date NOT NULL,
  notes text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON time_entries(project_id);
