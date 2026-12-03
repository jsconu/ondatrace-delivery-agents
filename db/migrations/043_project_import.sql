-- 043_project_import.sql
-- Supports Project Import from CSV/Excel: a multi-step upload -> column-mapping -> confirm flow
-- that lets a human bring an existing project in from another PM tool's export (Jira, Azure
-- DevOps, Monday, Smartsheet, MS Project, or anything else exporting CSV/XLSX) without building a
-- live API connector for each one. This is file-based and on-demand only -- no ongoing sync.
--
-- project_import_uploads holds a parsed file's rows between the upload and confirm requests --
-- this app is committed to near-zero client-JS, so re-embedding potentially hundreds of parsed
-- rows as hidden form fields across two POSTs isn't viable. Mirrors intake_sessions' own "a table
-- is the multi-turn state store" precedent. No expiry/cleanup mechanism -- an abandoned upload
-- (never confirmed) just sits here harmlessly as a small jsonb blob; a real, accepted gap if this
-- ever accumulates enough to matter, not solved here.

CREATE TABLE project_import_uploads (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  uploaded_by uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  target_project_id uuid REFERENCES projects(id) ON DELETE CASCADE,
  mode text NOT NULL CHECK (mode IN ('agile', 'waterfall')),
  filename text NOT NULL,
  headers jsonb NOT NULL,
  raw_rows jsonb NOT NULL,
  detected_profile text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON project_import_uploads(org_id);

-- One row per project this feature has ever created -- the source list for the "refresh a
-- project previously imported via this feature" picker (never a query against ALL projects: an
-- Intake-built project must never appear as a refresh target, since it has no import identity for
-- row-matching to key off).
CREATE TABLE project_imports (
  project_id uuid PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  mode text NOT NULL CHECK (mode IN ('agile', 'waterfall')),
  source_label text,
  last_imported_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON project_imports(org_id);
