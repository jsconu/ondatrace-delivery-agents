-- 011_project_signals.sql
-- An org-level inbox for messages that don't belong to any project yet -- genuinely separate
-- from comms_log (project_id NOT NULL there, and every existing sync path requires a
-- pre-existing project). Manual paste ingestion only this pass -- no real connector exists to
-- sync email/chat/meeting-transcript data from; a real one can feed this same table later
-- without redesigning anything downstream. status gets a real CHECK from the start on both
-- tables (a fixed, small, known set of values) -- the lesson already learned once this session
-- (comms_drafts.approval_status needed a retrofitted CHECK after starting without one).

CREATE TABLE inbox_messages (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  source text NOT NULL,           -- free text: "email" | "chat" | "meeting_transcript" | ...
  author text,
  body text NOT NULL,
  occurred_at timestamptz,
  status text NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'reviewed')),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON inbox_messages(org_id);

CREATE TABLE project_suggestions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  inbox_message_id uuid NOT NULL REFERENCES inbox_messages(id) ON DELETE CASCADE,
  suggested_name text NOT NULL,
  rationale text NOT NULL,
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'dismissed', 'started')),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON project_suggestions(org_id);
