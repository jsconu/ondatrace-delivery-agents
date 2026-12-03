-- 089_meeting_source_owner.sql
-- Automatic meeting transcripts come through one person's delegated Microsoft connection.
-- Until Ondatrace can verify source-native Teams ACLs, derived intelligence from that transcript
-- must fail closed to the connecting member rather than becoming organization-readable.
--
-- NULL owner_user_id means organization-provided/manual meeting evidence. A non-NULL owner is a
-- personal source audience and is intersected into every derived Attention item's evidence access.

ALTER TABLE meeting_records
  ADD COLUMN owner_user_id uuid REFERENCES users(id) ON DELETE SET NULL;

CREATE INDEX meeting_records_owner_idx ON meeting_records(org_id, owner_user_id)
  WHERE owner_user_id IS NOT NULL;
