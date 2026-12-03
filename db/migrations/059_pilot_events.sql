-- 059_pilot_events.sql
-- Minimal product-learning instrumentation for design-partner pilots.
-- This records only high-level product milestones and respects users.analytics_opt_out.

CREATE TABLE pilot_events (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid REFERENCES orgs(id) ON DELETE CASCADE,
  user_id uuid REFERENCES users(id) ON DELETE SET NULL,
  event_name text NOT NULL
    CHECK (event_name IN (
      'discovered_work_draft_created',
      'discovered_project_confirmed',
      'attention_proposal_reviewed',
      'attention_finding_reviewed',
      'decision_outcome_recorded'
    )),
  entity_type text,
  entity_id uuid,
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX pilot_events_org_created_idx ON pilot_events(org_id, created_at DESC);
CREATE INDEX pilot_events_name_created_idx ON pilot_events(event_name, created_at DESC);
