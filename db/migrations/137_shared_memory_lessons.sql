CREATE TABLE shared_memory_lessons (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  source_key text NOT NULL,
  content text NOT NULL,
  status text NOT NULL DEFAULT 'proposed' CHECK(status IN ('proposed','active','archived')),
  proposed_by uuid REFERENCES users(id) ON DELETE SET NULL,
  reviewed_by uuid REFERENCES users(id) ON DELETE SET NULL,
  review_after timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(org_id,source_key)
);
CREATE TABLE shared_memory_lesson_events (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  lesson_id uuid NOT NULL REFERENCES shared_memory_lessons(id) ON DELETE CASCADE,
  actor_user_id uuid REFERENCES users(id) ON DELETE SET NULL,
  action text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TRIGGER shared_lesson_revision AFTER INSERT OR UPDATE OR DELETE ON shared_memory_lessons
  FOR EACH ROW EXECUTE FUNCTION bump_reasoning_revision();
