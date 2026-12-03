-- Source-wide revision/lease remains the unit of completion. Delivered chunk indices
-- prove only that bounded text was returned, never model understanding or approval.
-- No source body is copied. Reclaiming an expired lease resets delivery coverage.
ALTER TABLE assistant_triage_entries
  ADD COLUMN delivered_chunks integer[] NOT NULL DEFAULT '{}';
