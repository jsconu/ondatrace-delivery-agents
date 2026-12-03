ALTER TABLE follow_up_reviews ADD COLUMN requested_by_user_id uuid REFERENCES users(id) ON DELETE SET NULL;
ALTER TABLE follow_up_reviews ADD COLUMN is_personal boolean NOT NULL DEFAULT false;
ALTER TABLE follow_up_reviews ADD COLUMN context_project_ids jsonb NOT NULL DEFAULT '[]'::jsonb;
CREATE UNIQUE INDEX personal_follow_up_active_uidx ON follow_up_reviews(org_id, requested_by_user_id, entity_type, entity_id)
 WHERE is_personal AND status IN ('scheduled', 'due');
