CREATE TABLE metric_definitions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  name text NOT NULL,
  unit text,
  target_value numeric,
  direction text CHECK (direction IN ('higher_is_better', 'lower_is_better')),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON metric_definitions(project_id);

CREATE TABLE metric_values (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  metric_id uuid NOT NULL REFERENCES metric_definitions(id) ON DELETE CASCADE,
  value numeric NOT NULL,
  recorded_date date NOT NULL,
  notes text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON metric_values(metric_id);
