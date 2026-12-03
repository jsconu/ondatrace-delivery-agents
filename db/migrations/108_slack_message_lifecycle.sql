-- Keep retired source identities so immutable evidence references continue to fail closed.
ALTER TABLE inbox_messages ADD COLUMN source_state text NOT NULL DEFAULT 'current'
  CHECK (source_state IN ('current', 'superseded', 'deleted'));
ALTER TABLE comms_log ADD COLUMN source_state text NOT NULL DEFAULT 'current'
  CHECK (source_state IN ('current', 'superseded', 'deleted'));

-- Connector-scoped ordering and deletion tombstones protect against retries and in-flight pulls.
-- No source body is stored in this event ledger.
CREATE TABLE slack_message_mutations (
  org_connector_id uuid NOT NULL REFERENCES org_connectors(id) ON DELETE CASCADE,
  external_id text NOT NULL,
  revision numeric(20,6) NOT NULL,
  kind text NOT NULL CHECK (kind IN ('edited', 'deleted')),
  observed_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_connector_id, external_id)
);
