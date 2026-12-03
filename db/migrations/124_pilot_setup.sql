-- Pilot setup (docs/implementation/pilot-scope.md, pmo_agents/pilot_setup.py): each person says what
-- they do in the organization, which decides what Today leads with; the Owner picks the organization's
-- sources for the pilot, at most three (meeting transcripts don't count toward them).
ALTER TABLE user_orgs ADD COLUMN IF NOT EXISTS work_role text
  CHECK (work_role IN ('leader', 'project_manager'));
ALTER TABLE orgs ADD COLUMN IF NOT EXISTS pilot_sources text[]
  CHECK (pilot_sources IS NULL OR cardinality(pilot_sources) <= 3);
