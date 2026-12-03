-- 060_meeting_agent.sql
-- Meeting Agent (BACKLOG.md item 9): turns a meeting transcript into state_change_proposals (ADR-0004)
-- -- a task field change, a new action-item task, a new risk or a new issue -- each citing a short
-- verbatim excerpt. Nothing it proposes changes verified project state until a person accepts it.
--
-- Raw transcript text is DISCARDED once analysis finishes. The one honest exception: a transcript that
-- could not be confidently attributed to a project is held while it waits for a person to pick one
-- (extraction needs that project's real tasks and risks), so transcript_text is only ever non-NULL
-- while the meeting is in an open state. The CHECK makes "discarded after extraction" a schema-level
-- guarantee rather than a convention the code happens to follow.
--
-- Unattributed meetings keep their own needs_attribution state rather than a workspace_ambiguities
-- row: refresh_workspace_discovery deletes every open ambiguity on each run, which would silently
-- drop a meeting that is still holding its transcript.

CREATE TABLE meeting_records (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  source text NOT NULL,                 -- 'teams' first; 'zoom'/'webex' later; 'manual' for pasted
  external_id text,                     -- the source's own meeting/transcript id, for idempotent ingest
  title text NOT NULL,
  occurred_at timestamptz,
  attendees jsonb NOT NULL DEFAULT '[]'::jsonb,   -- [{"name": ..., "email": ...}]
  project_id uuid REFERENCES projects(id) ON DELETE SET NULL,
  attribution_method text CHECK (attribution_method IN ('attendees', 'title', 'llm', 'human')),
  attribution_note text,                -- one line on why: which signal decided it
  status text NOT NULL DEFAULT 'queued'
    CHECK (status IN ('queued', 'needs_attribution', 'processed', 'dismissed')),
  transcript_text text,
  -- Failed analysis attempts. Past a small cap a meeting is left alone rather than re-billed on every
  -- run forever (the same guard inbox_messages.scan_attempts gives Project Signal Agent).
  process_attempts integer NOT NULL DEFAULT 0,
  proposals_created integer,
  processed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT meeting_records_transcript_discarded_check
    CHECK (status IN ('queued', 'needs_attribution') OR transcript_text IS NULL)
);
CREATE INDEX meeting_records_org_status_idx ON meeting_records(org_id, status);
-- Same external-identity dedupe pattern as tasks/comms_log/inbox_messages: re-pulling the same Teams
-- meeting must never create a second record.
CREATE UNIQUE INDEX meeting_records_external_identity_uidx ON meeting_records(org_id, source, external_id)
  WHERE external_id IS NOT NULL;

-- Consent. A transcript captures EVERYONE in the meeting, not just the person who connected an
-- account, so two independent opt-ins are required before anything is analyzed:
--   1. an org Owner turns analysis on for the whole org (off by default for every org, new ones
--      included), and
--   2. each user separately re-consents their own Microsoft connection with the transcript scopes.
ALTER TABLE orgs ADD COLUMN meeting_analysis_enabled boolean NOT NULL DEFAULT false;
-- Set only by a fresh consent flow that actually requested the transcript scopes -- never inferred
-- from an existing calendar connection, whose token was granted without them.
ALTER TABLE user_calendar_connections ADD COLUMN transcripts_enabled boolean NOT NULL DEFAULT false;
