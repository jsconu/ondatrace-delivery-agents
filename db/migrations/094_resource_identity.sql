-- 094_resource_identity.sql
-- Optional stable identity for planned resource allocations. Name-only rows remain supported.
-- Email improves deterministic matching but never auto-verifies a project relationship.

ALTER TABLE resource_allocations
  ADD COLUMN person_email text;

CREATE INDEX resource_allocations_person_email_idx
  ON resource_allocations (lower(person_email))
  WHERE person_email IS NOT NULL;
