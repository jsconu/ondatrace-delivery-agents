-- 066_task_hierarchy_and_sources.sql
-- A layered schedule (phase > deliverable > task) where every line says where it came from.
--
-- tasks.parent_task_id: a task's parent line. Depth is capped at three levels in application code
-- (pmo_agents.schedule.hierarchy); the level is derived from the chain, not stored. A deleted parent
-- takes its children with it, like deleting a summary row in the source tool.
--
-- task_sources: every source that contributed to a task -- a connector (Jira), a file import
-- (e.g. "MS Project export"), a person adding it in Ondatrace, or an email or meeting behind an
-- accepted change. One row per (task, source, source_key); source_key is the source's own id for the
-- item (an issue key, a message id) or its label. `fields` lists which task fields it supplied.
-- inbox_message_id links a message source, so a personal mailbox's text stays with its owner
-- (source_access.py) when the line is shown.

ALTER TABLE tasks ADD COLUMN parent_task_id uuid REFERENCES tasks(id) ON DELETE CASCADE;
ALTER TABLE tasks ADD CONSTRAINT tasks_parent_not_self CHECK (parent_task_id IS NULL OR parent_task_id <> id);
CREATE INDEX tasks_parent_task_id_idx ON tasks(parent_task_id) WHERE parent_task_id IS NOT NULL;

CREATE TABLE task_sources (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  task_id uuid NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  source text NOT NULL,
  source_key text NOT NULL,
  label text NOT NULL,
  external_source text,
  external_id text,
  inbox_message_id uuid REFERENCES inbox_messages(id) ON DELETE SET NULL,
  url text,
  fields jsonb NOT NULL DEFAULT '[]'::jsonb,
  first_seen_at timestamptz NOT NULL DEFAULT now(),
  observed_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (task_id, source, source_key)
);
CREATE INDEX ON task_sources(task_id);

-- Backfill from what is already recorded on each task.
-- Connector-synced tasks: external_source holds the org_connectors id.
INSERT INTO task_sources (task_id, source, source_key, label, external_source, external_id, fields)
SELECT t.id, oc.connector_type, t.external_id, t.external_id, t.external_source, t.external_id,
       '["title","owner","status","due_date","planned_start_date"]'::jsonb
FROM tasks t JOIN org_connectors oc ON oc.id::text = t.external_source
WHERE t.external_id IS NOT NULL
ON CONFLICT DO NOTHING;

-- File-imported tasks: external_source is the literal 'csv_import'; the file's tool comes from the
-- project's import record.
INSERT INTO task_sources (task_id, source, source_key, label, external_source, external_id, fields)
SELECT t.id, 'file_import', COALESCE(t.external_id, t.id::text),
       COALESCE(pi.source_label, 'File import') || COALESCE(' · ' || t.external_id, ''),
       t.external_source, t.external_id,
       '["title","owner","status","due_date","planned_start_date"]'::jsonb
FROM tasks t LEFT JOIN project_imports pi ON pi.project_id = t.project_id
WHERE t.external_source = 'csv_import'
ON CONFLICT DO NOTHING;

-- Everything else was added in Ondatrace, by a person or an accepted proposal.
INSERT INTO task_sources (task_id, source, source_key, label, fields)
SELECT t.id, 'ondatrace', 'created', 'Added in Ondatrace', '["title"]'::jsonb
FROM tasks t
WHERE t.external_source IS NULL
ON CONFLICT DO NOTHING;

-- Accepted changes to a task keep the messages they cited.
INSERT INTO task_sources (task_id, source, source_key, label, inbox_message_id, fields)
SELECT DISTINCT ON (p.target_id, m.id)
       p.target_id, m.source, m.id::text,
       COALESCE(NULLIF(m.author, ''), replace(m.source, '_', ' ')),
       m.id, jsonb_build_array(p.field_name)
FROM state_change_proposals p
CROSS JOIN LATERAL jsonb_array_elements(COALESCE(p.evidence_refs, '[]'::jsonb)) ref
JOIN inbox_messages m ON m.id::text = ref->>'message_id' AND m.org_id = p.org_id
JOIN tasks t ON t.id = p.target_id
WHERE p.status = 'accepted' AND p.target_type = 'task' AND p.target_id IS NOT NULL
  AND jsonb_typeof(ref) = 'object'
ON CONFLICT DO NOTHING;
