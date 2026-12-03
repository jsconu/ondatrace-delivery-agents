-- 065_attention_alerts.sql
-- Alerts when a high-severity attention finding appears or gets worse
-- (pmo_agents/notifications/attention_alerts.py).
--
-- Findings can't be deduplicated by id: cross-project findings are resolved and re-inserted on every
-- portfolio cycle, so the same underlying problem gets a new id each time. attention_alerts instead
-- records one row per alert_key -- a stable key built from the finding's type and evidence -- with the
-- highest severity already alerted. A new key alerts once; the same key alerts again only if its
-- severity rises.
--
-- Numbered 065 because the open codex/evidence-first-replay branch already uses 062-064.

ALTER TABLE notifications DROP CONSTRAINT IF EXISTS notifications_kind_check;
ALTER TABLE notifications ADD CONSTRAINT notifications_kind_check
  CHECK (kind IN ('digest', 'milestone_stress', 'milestone_success', 'connection_reauth', 'attention_alert'));

CREATE TABLE attention_alerts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  alert_key text NOT NULL,
  severity text NOT NULL CHECK (severity IN ('high', 'critical')),
  finding_id uuid REFERENCES portfolio_findings(id) ON DELETE SET NULL,
  notification_id uuid REFERENCES notifications(id) ON DELETE SET NULL,
  first_alerted_at timestamptz NOT NULL DEFAULT now(),
  last_alerted_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, alert_key)
);
