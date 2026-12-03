-- Personal feedback is durable; historical facts stay in existing reviewed records.
-- Master owns migration 110; migration 111 is reserved by the separate, undeployed healthcare-security branch.
CREATE TABLE longitudinal_memory_reviews (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  pattern_key text NOT NULL CHECK (pattern_key ~ '^[0-9a-f]{64}$'),
  reason text NOT NULL CHECK (reason IN ('wrong_interpretation','not_useful','already_handled','restored')),
  reviewed_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (user_id,org_id) REFERENCES user_orgs(user_id,org_id) ON DELETE CASCADE
);
CREATE INDEX longitudinal_memory_review_latest_idx
  ON longitudinal_memory_reviews(org_id,user_id,pattern_key,id DESC);

CREATE INDEX longitudinal_approved_history_idx ON state_change_proposals(org_id,reviewed_at,id)
  WHERE status='accepted' AND reviewed_at IS NOT NULL;
CREATE INDEX longitudinal_decision_links_idx ON decision_records USING gin(linked_change_proposal_ids);

-- Supports the decision-outcome reader's organization-scoped keyset walk over applied changes.
-- Keep the expression identical to decision_outcome_memory.py's ordering so multi-year history
-- does not devolve into a full table sort as the decision table grows.
CREATE INDEX longitudinal_decision_outcome_history_idx
  ON decision_records(org_id, (COALESCE(outcome_checked_at, decided_at, created_at)), id)
  WHERE applied_change <> '{}'::jsonb;


-- Durable lifecycle facts for project risks. This stores state transitions and fingerprints only,
-- never source bodies. Existing rows get a conservative opening fact from their recorded first
-- detection; prior transitions cannot be reconstructed and are not invented.
CREATE TABLE longitudinal_risk_events (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  risk_id uuid NOT NULL REFERENCES risk_register(id) ON DELETE CASCADE,
  risk_key text NOT NULL,
  event_type text NOT NULL CHECK (event_type IN (
    'opened','reobserved','needs_confirmation','reopened','severity_changed','resolved'
  )),
  severity text,
  evidence_fingerprint text CHECK (
    evidence_fingerprint IS NULL OR evidence_fingerprint ~ '^[0-9a-f]{64}$'
  ),
  occurred_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX longitudinal_risk_events_project_time_idx
  ON longitudinal_risk_events(org_id,project_id,occurred_at,id);
CREATE INDEX longitudinal_risk_events_risk_time_idx
  ON longitudinal_risk_events(risk_id,occurred_at,id);

INSERT INTO longitudinal_risk_events(
  org_id,project_id,risk_id,risk_key,event_type,severity,occurred_at
)
SELECT p.org_id,r.project_id,r.id,COALESCE(r.risk_key,r.id::text),'opened',r.severity,
       COALESCE(r.first_detected_date::timestamptz,r.updated_at)
FROM risk_register r JOIN projects p ON p.id=r.project_id;

INSERT INTO longitudinal_risk_events(
  org_id,project_id,risk_id,risk_key,event_type,severity,occurred_at
)
SELECT p.org_id,r.project_id,r.id,COALESCE(r.risk_key,r.id::text),
       CASE WHEN r.lifecycle_status='resolved' THEN 'resolved' ELSE 'needs_confirmation' END,
       r.severity,COALESCE(r.resolved_at,r.updated_at)
FROM risk_register r JOIN projects p ON p.id=r.project_id
WHERE r.lifecycle_status IN ('resolved','needs_confirmation');


-- Personal lesson review history is append-only by construction: every accept/reject/archive is
-- a new row. A later accepted row for the same semantic_key supersedes the earlier accepted lesson
-- without rewriting it. Rejections of a new candidate do not erase a previously accepted lesson.
CREATE TABLE longitudinal_personal_lesson_reviews (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  semantic_key text NOT NULL,
  pattern_key text NOT NULL CHECK (pattern_key ~ '^[0-9a-f]{64}$'),
  action text NOT NULL CHECK (action IN ('accepted','rejected','archived')),
  content text CHECK (content IS NULL OR length(btrim(content)) BETWEEN 1 AND 500),
  reason text,
  reviewed_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (user_id,org_id) REFERENCES user_orgs(user_id,org_id) ON DELETE CASCADE,
  CHECK ((action='accepted' AND content IS NOT NULL) OR action<>'accepted')
);
CREATE INDEX longitudinal_personal_lesson_latest_idx
  ON longitudinal_personal_lesson_reviews(org_id,user_id,semantic_key,id DESC);
CREATE INDEX longitudinal_personal_lesson_pattern_idx
  ON longitudinal_personal_lesson_reviews(org_id,user_id,pattern_key,id DESC);
