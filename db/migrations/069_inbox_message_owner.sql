-- 069_inbox_message_owner.sql
-- Record who owns a message when it is pulled in (source_access.py).
--
-- Until now ownership was worked out after the fact: external_source (plain text) was matched
-- against the user_email_connections / user_calendar_connections ids, with a fallback guess from
-- the source name. A new personal connector would have been treated as shared unless someone
-- remembered to extend that guess, and deleting a connection lost the owner.
--
-- is_personal: the message came from one person's connected account; only its owner may read it.
-- owner_user_id: that person. NULL on a personal message (owner deleted, or unknown at backfill)
-- means nobody may read it.

-- IF NOT EXISTS: this migration was first written as 066, so a database that ran it under that
-- number already has the columns.
ALTER TABLE inbox_messages ADD COLUMN IF NOT EXISTS is_personal boolean NOT NULL DEFAULT false;
ALTER TABLE inbox_messages ADD COLUMN IF NOT EXISTS owner_user_id uuid REFERENCES users(id) ON DELETE SET NULL;
ALTER TABLE inbox_messages DROP CONSTRAINT IF EXISTS inbox_messages_owner_is_personal;
ALTER TABLE inbox_messages ADD CONSTRAINT inbox_messages_owner_is_personal
  CHECK (owner_user_id IS NULL OR is_personal);

-- Backfill, using the same rules source_access.py applied before this migration.
UPDATE inbox_messages m SET is_personal = true, owner_user_id = e.user_id
FROM user_email_connections e WHERE e.id::text = m.external_source;

UPDATE inbox_messages m SET is_personal = true, owner_user_id = c.user_id
FROM user_calendar_connections c WHERE c.id::text = m.external_source;

UPDATE inbox_messages SET is_personal = true
WHERE NOT is_personal AND external_source IS NOT NULL
  AND (source LIKE '%\_email' OR source LIKE '%\_calendar');
