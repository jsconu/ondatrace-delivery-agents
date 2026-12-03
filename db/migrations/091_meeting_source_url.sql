-- 091_meeting_source_url.sql
-- Preserve a safe native meeting URL so evidence-backed findings can drill back to the source app.
-- The URL is descriptive provenance only; it is never fetched by Ondatrace during review.

ALTER TABLE meeting_records ADD COLUMN source_url text;
