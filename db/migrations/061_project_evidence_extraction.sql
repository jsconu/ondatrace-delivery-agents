-- 061_project_evidence_extraction.sql
-- The source signals a project was discovered from (project_evidence_links, migration 058) are read
-- once for the risks, issues and tasks they establish, which become state_change_proposals
-- (pmo_agents/project_evidence.py). extracted_at records that a link has been read, so re-running
-- never re-bills the same message or proposes the same thing twice.
ALTER TABLE project_evidence_links ADD COLUMN extracted_at timestamptz;
