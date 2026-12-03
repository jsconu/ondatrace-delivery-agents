-- A real, PM-facing per-project override for how often an internal_team update auto-drafts and
-- which audience it targets. The existing cadence mechanism (orchestrator_agent.agent's
-- comms_cadence_days_by_influence) is org-wide and driven indirectly through a stakeholder's
-- Intake-recorded influence level -- useful as a sensible default, but not something a PM can see
-- or change from the product itself. This column is checked FIRST by the scheduled-cycle cadence
-- logic; the influence-based org default only applies when a project has no explicit override.
ALTER TABLE projects ADD COLUMN comms_cadence_days integer;
ALTER TABLE projects ADD COLUMN comms_default_audience text
  CHECK (comms_default_audience IN ('internal_team', 'client_stakeholder', 'executive', 'escalation'));
