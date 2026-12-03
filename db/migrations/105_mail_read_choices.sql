-- 105_mail_read_choices.sql
-- Which mail a person's connected account skips (Your accounts -> "What Ondatrace reads"). Each entry
-- is {"id": provider label/classification id, "name": what the person saw}. Gmail connections made from
-- now on start by skipping Promotions, Social and Forums; existing connections keep reading everything
-- until their owner chooses. read_choices_confirmed_at is set once the person has saved a choice.
ALTER TABLE user_email_connections ADD COLUMN IF NOT EXISTS skip_labels jsonb NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE user_email_connections ADD COLUMN IF NOT EXISTS read_choices_confirmed_at timestamptz;
