-- Explicit priority reports can tune personal ranking, separately from truth corrections.
ALTER TABLE attention_feedback ADD COLUMN feedback_origin text NOT NULL DEFAULT 'helpfulness'
  CHECK (feedback_origin IN ('helpfulness','result_report'));
ALTER TABLE attention_feedback ADD COLUMN reason text;
