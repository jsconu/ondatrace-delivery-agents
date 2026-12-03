-- 104_site_connections.sql
-- A whole Jira site connected once for the organization (Sources -> Connect Jira), so Ondatrace can
-- list its projects and import the ones a person picks (pmo_agents/jira_import.py). The site row is
-- category 'site' with no project; each imported project gets its own ordinary 'ppm' connector that
-- syncs its issues and points back at the site row in its config.
ALTER TABLE org_connectors DROP CONSTRAINT IF EXISTS org_connectors_category_check;
ALTER TABLE org_connectors ADD CONSTRAINT org_connectors_category_check
  CHECK (category = ANY (ARRAY['ppm', 'comms', 'signal', 'site']));

ALTER TABLE org_connectors DROP CONSTRAINT IF EXISTS org_connectors_project_id_by_category_check;
ALTER TABLE org_connectors ADD CONSTRAINT org_connectors_project_id_by_category_check
  CHECK ((category IN ('ppm', 'comms') AND project_id IS NOT NULL)
      OR (category IN ('signal', 'site') AND project_id IS NULL));

-- A milestone worth counting in pilot analytics: projects brought in from a connected Jira site.
ALTER TABLE pilot_events DROP CONSTRAINT IF EXISTS pilot_events_event_name_check;
ALTER TABLE pilot_events ADD CONSTRAINT pilot_events_event_name_check
  CHECK (event_name = ANY (ARRAY['discovered_work_draft_created', 'discovered_project_confirmed',
    'attention_proposal_reviewed', 'attention_finding_reviewed', 'decision_outcome_recorded',
    'jira_projects_imported']));
