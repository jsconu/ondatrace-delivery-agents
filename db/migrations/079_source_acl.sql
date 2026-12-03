-- A source restriction intersects personal ownership; it never overrides it.
ALTER TABLE inbox_messages ADD COLUMN access_mode text NOT NULL DEFAULT 'org'
  CHECK (access_mode IN ('org', 'restricted', 'revoked'));
ALTER TABLE inbox_messages ADD CONSTRAINT inbox_messages_org_id_unique UNIQUE (org_id, id);
CREATE TABLE source_access_grants (
  org_id uuid NOT NULL,
  message_id uuid NOT NULL,
  user_id uuid NOT NULL,
  PRIMARY KEY (org_id, message_id, user_id),
  FOREIGN KEY (org_id, message_id) REFERENCES inbox_messages(org_id, id) ON DELETE CASCADE,
  FOREIGN KEY (user_id, org_id) REFERENCES user_orgs(user_id, org_id) ON DELETE CASCADE
);
CREATE TABLE source_access_events (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  message_id uuid NOT NULL,
  actor_user_id uuid REFERENCES users(id) ON DELETE SET NULL,
  mode text NOT NULL,
  reader_user_ids jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
-- Immutable source IDs survive discovery-evidence FK cascades, so deletion cannot broaden access.
ALTER TABLE discovered_work ADD COLUMN source_message_ids jsonb NOT NULL DEFAULT '[]'::jsonb;
UPDATE discovered_work dw SET source_message_ids = COALESCE((
  SELECT jsonb_agg(dwe.inbox_message_id::text) FROM discovered_work_evidence dwe WHERE dwe.discovered_work_id = dw.id
), '[]'::jsonb);
ALTER TABLE task_sources ADD COLUMN source_message_id uuid;
UPDATE task_sources SET source_message_id = inbox_message_id;
-- Snapshot propagation's transitive evidence before any later risk/relationship deletion.
UPDATE portfolio_findings f SET evidence_refs = f.evidence_refs || COALESCE((
  SELECT jsonb_agg(e.value) FROM jsonb_array_elements(f.evidence_refs) ref
  JOIN project_relationships r ON ref->>'kind' = 'project_relationship'
    AND r.id::text = ref->>'relationship_id' AND r.org_id = f.org_id
  CROSS JOIN LATERAL jsonb_array_elements(r.evidence_refs) e
), '[]'::jsonb) || COALESCE((
  SELECT jsonb_agg(e.value) FROM jsonb_array_elements(f.evidence_refs) ref
  JOIN projects p ON p.id::text = ref->>'project_id' AND p.org_id = f.org_id
  JOIN risk_register r ON r.project_id = p.id AND ref->>'kind' = 'risk' AND r.risk_key = ref->>'key'
  CROSS JOIN LATERAL jsonb_array_elements(r.evidence) e
), '[]'::jsonb) || COALESCE((
  SELECT jsonb_agg(e.value) FROM jsonb_array_elements(f.evidence_refs) ref
  JOIN projects p ON p.id::text = ref->>'project_id' AND p.org_id = f.org_id
  JOIN issue_log i ON i.project_id = p.id AND ref->>'kind' = 'issue' AND i.issue_key = ref->>'key'
  CROSS JOIN LATERAL jsonb_array_elements(i.evidence) e
), '[]'::jsonb) WHERE f.finding_type = 'cross_project_impact';
