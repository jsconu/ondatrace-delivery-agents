-- Version reusable Work Signal classifications so prompt/tool/model changes invalidate old cache entries.
-- IF NOT EXISTS also repairs developer databases that may have run an earlier draft of migration 115.
ALTER TABLE inbox_messages
  ADD COLUMN IF NOT EXISTS signal_classification_version text;

DROP INDEX IF EXISTS inbox_signal_reuse_lookup_idx;
CREATE INDEX inbox_signal_reuse_lookup_idx
  ON inbox_messages(org_id, signal_classification_version, (md5(body)), created_at DESC)
  WHERE status='reviewed' AND source_state='current' AND access_mode<>'revoked';
