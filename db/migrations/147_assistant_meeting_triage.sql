-- Preserve source identity after raw transcript discard, and never promote a personal
-- meeting to shared evidence when its user's FK becomes NULL.
ALTER TABLE meeting_records ADD COLUMN is_personal boolean NOT NULL DEFAULT false;
ALTER TABLE meeting_records ADD COLUMN transcript_body_hash text
  CHECK (transcript_body_hash IS NULL OR length(transcript_body_hash)=64);
UPDATE meeting_records SET is_personal=(owner_user_id IS NOT NULL),
  transcript_body_hash=encode(digest(transcript_text,'sha256'),'hex');
ALTER TABLE meeting_records ADD CONSTRAINT meeting_records_org_id_unique UNIQUE(org_id,id);
CREATE FUNCTION maintain_meeting_source_identity() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.is_personal := NEW.is_personal OR NEW.owner_user_id IS NOT NULL;
  IF TG_OP='UPDATE' THEN
    NEW.is_personal := NEW.is_personal OR OLD.is_personal;
  END IF;
  IF NEW.transcript_text IS NOT NULL THEN
    NEW.transcript_body_hash := encode(digest(NEW.transcript_text,'sha256'),'hex');
  ELSIF TG_OP='UPDATE' THEN
    NEW.transcript_body_hash := OLD.transcript_body_hash;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER meeting_source_identity BEFORE INSERT OR UPDATE ON meeting_records
  FOR EACH ROW EXECUTE FUNCTION maintain_meeting_source_identity();

ALTER TABLE assistant_triage_batches ADD COLUMN source_kind text NOT NULL DEFAULT 'inbox'
  CHECK (source_kind IN ('inbox','meeting'));
CREATE TABLE assistant_meeting_triage_entries (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL,
  meeting_id uuid NOT NULL,
  source_revision text NOT NULL CHECK (length(source_revision)=64),
  batch_id uuid NOT NULL,
  delivered_chunks integer[] NOT NULL DEFAULT '{}',
  submission_id uuid,
  submission_hash text,
  submitted_at timestamptz,
  disposition_reason text,
  result jsonb,
  UNIQUE(org_id,meeting_id,source_revision),
  FOREIGN KEY(org_id,meeting_id) REFERENCES meeting_records(org_id,id) ON DELETE CASCADE,
  FOREIGN KEY(org_id,batch_id) REFERENCES assistant_triage_batches(org_id,id) ON DELETE CASCADE,
  CHECK ((submitted_at IS NULL AND submission_id IS NULL AND submission_hash IS NULL AND disposition_reason IS NULL AND result IS NULL)
    OR (submitted_at IS NOT NULL AND submission_id IS NOT NULL AND submission_hash IS NOT NULL AND disposition_reason IS NOT NULL AND result IS NOT NULL))
);
CREATE INDEX assistant_meeting_triage_batch_idx ON assistant_meeting_triage_entries(batch_id);
