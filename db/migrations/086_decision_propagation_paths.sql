-- Current representative path is distinct from immutable evidence/review history.
-- Existing direct impacts receive a path on their next refresh; no review IDs change.
ALTER TABLE decision_impacts ADD COLUMN propagation_path jsonb NOT NULL DEFAULT '[]'::jsonb
  CHECK (jsonb_typeof(propagation_path) = 'array');
