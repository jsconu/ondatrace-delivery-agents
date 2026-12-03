-- 056_workspace_discovery.sql
-- Source-first workspace discovery: Nopmo proposes structure from messy work rather than requiring
-- users to model projects perfectly before the system can help.

CREATE TABLE discovered_work (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  working_name text NOT NULL,
  summary text,
  work_type text NOT NULL DEFAULT 'unknown'
    CHECK (work_type IN ('project', 'program', 'workstream', 'initiative', 'unknown')),
  status text NOT NULL DEFAULT 'proposed'
    CHECK (status IN ('proposed', 'accepted', 'linked', 'dismissed', 'merged')),
  confidence numeric NOT NULL DEFAULT 0.50
    CHECK (confidence >= 0 AND confidence <= 1),
  aliases jsonb NOT NULL DEFAULT '[]'::jsonb,
  inferred_sponsor text,
  inferred_target_date date,
  likely_project_id uuid REFERENCES projects(id) ON DELETE SET NULL,
  project_match_confidence numeric
    CHECK (project_match_confidence IS NULL OR (project_match_confidence >= 0 AND project_match_confidence <= 1)),
  ambiguity_reason text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX discovered_work_org_idx ON discovered_work(org_id, status, confidence DESC);

CREATE TABLE discovered_work_evidence (
  discovered_work_id uuid NOT NULL REFERENCES discovered_work(id) ON DELETE CASCADE,
  inbox_message_id uuid NOT NULL REFERENCES inbox_messages(id) ON DELETE CASCADE,
  match_reason text NOT NULL,
  confidence numeric NOT NULL DEFAULT 0.50
    CHECK (confidence >= 0 AND confidence <= 1),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (discovered_work_id, inbox_message_id)
);
CREATE INDEX discovered_work_evidence_message_idx ON discovered_work_evidence(inbox_message_id);

CREATE TABLE workspace_ambiguities (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  ambiguity_type text NOT NULL
    CHECK (ambiguity_type IN ('same_work', 'existing_project_match', 'owner', 'date', 'project_boundary')),
  subject_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
  question text NOT NULL,
  evidence_refs jsonb NOT NULL DEFAULT '[]'::jsonb,
  confidence numeric CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
  status text NOT NULL DEFAULT 'open'
    CHECK (status IN ('open', 'resolved', 'dismissed')),
  resolution jsonb,
  resolved_by text,
  resolved_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX workspace_ambiguities_org_idx ON workspace_ambiguities(org_id, status, created_at DESC);
