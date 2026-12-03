ALTER TABLE follow_up_reviews ADD COLUMN coordination_state text
  CHECK (coordination_state IN ('assigned','acknowledged','blocked','completed','cancelled'));
ALTER TABLE follow_up_reviews ADD COLUMN assigned_to_user_id uuid REFERENCES users(id) ON DELETE SET NULL;
ALTER TABLE follow_up_reviews ADD COLUMN coordination_version integer NOT NULL DEFAULT 0;
ALTER TABLE follow_up_reviews ADD COLUMN coordination_request_id uuid;
CREATE UNIQUE INDEX shared_review_request ON follow_up_reviews(org_id,requested_by_user_id,coordination_request_id)
  WHERE coordination_state IS NOT NULL;
CREATE UNIQUE INDEX shared_review_active_item ON follow_up_reviews(org_id,entity_type,entity_id)
  WHERE coordination_state IN ('assigned','acknowledged','blocked');
CREATE TABLE shared_follow_up_events (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  review_id uuid NOT NULL REFERENCES follow_up_reviews(id) ON DELETE CASCADE,
  actor_user_id uuid REFERENCES users(id) ON DELETE SET NULL,
  owner_user_id uuid REFERENCES users(id) ON DELETE SET NULL,
  version integer NOT NULL,
  action text NOT NULL,
  note text NOT NULL,
  request_id uuid NOT NULL,
  payload jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE(review_id,request_id), UNIQUE(review_id,version)
);
CREATE INDEX shared_review_history ON shared_follow_up_events(org_id,review_id,id);
