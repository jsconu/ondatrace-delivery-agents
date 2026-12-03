ALTER TABLE projects ADD COLUMN operating_mode text NOT NULL DEFAULT 'autonomous'
  CHECK (operating_mode IN ('autonomous', 'coaching'));
