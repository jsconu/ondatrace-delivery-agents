-- 095_multi_claim_contradictions.sql
-- One unresolved same-field disagreement can contain every active source claim instead of N^2 pairs.
-- claim_a/claim_b remain for backward compatibility and deterministic two-sided actions.

ALTER TABLE contradiction_records
  ADD COLUMN claim_set jsonb NOT NULL DEFAULT '[]'::jsonb
    CHECK (jsonb_typeof(claim_set) = 'array');
