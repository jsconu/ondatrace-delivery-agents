-- Who else was on a message (an email's To and Cc addresses), so leader_sharing can tell whether a
-- project team member took part when the project manager sent it (pilot spec, "What reaches the
-- leader"). Empty for messages stored before this and for sources without participants.
ALTER TABLE inbox_messages ADD COLUMN IF NOT EXISTS participants text[] NOT NULL DEFAULT '{}';
