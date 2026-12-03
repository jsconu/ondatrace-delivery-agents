-- Provider page tokens can reveal source identifiers. Store only authenticated ciphertext.
ALTER TABLE org_connectors ADD COLUMN signal_sync_checkpoint text;
