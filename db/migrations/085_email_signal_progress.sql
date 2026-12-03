-- Mailbox credentials are personal; ingestion progress belongs to a particular organization.
-- Do not seed from the old global watermark: another org may have advanced it. Replay dedupes.
ALTER TABLE user_email_connections ADD COLUMN signal_account_generation uuid;

CREATE TABLE email_signal_sync_states (
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  connection_id uuid NOT NULL REFERENCES user_email_connections(id) ON DELETE CASCADE,
  account_generation uuid,
  checkpoint text, -- authenticated encryption; contains opaque provider paging state
  last_synced_at timestamptz,
  PRIMARY KEY (org_id, connection_id)
);
CREATE INDEX email_signal_pending_idx ON email_signal_sync_states(connection_id, org_id)
  WHERE checkpoint IS NOT NULL;
