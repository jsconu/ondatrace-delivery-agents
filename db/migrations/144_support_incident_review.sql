-- A possible incident needs an explicit human review before the reporter may confirm closure.
-- Keep the attestation on the response event so retries cannot alter its meaning.
ALTER TABLE support_case_events ADD COLUMN resolution_reviewed boolean NOT NULL DEFAULT false;
ALTER TABLE support_cases ADD COLUMN reporter_can_resolve boolean NOT NULL DEFAULT false;
