-- In-app notices when an org's AI use reaches 80 and 100 percent of its monthly budget.
ALTER TABLE notifications DROP CONSTRAINT IF EXISTS notifications_kind_check;
ALTER TABLE notifications ADD CONSTRAINT notifications_kind_check
  CHECK (kind IN ('digest', 'milestone_stress', 'milestone_success', 'connection_reauth', 'attention_alert',
                  'ai_usage_80', 'ai_usage_100'));
