ALTER TABLE user_orgs ADD COLUMN attention_calibration_enabled boolean NOT NULL DEFAULT true;
CREATE TABLE attention_feedback (
  org_id uuid NOT NULL,
  user_id uuid NOT NULL,
  item_type text NOT NULL CHECK (item_type IN ('finding', 'proposal', 'decision')),
  item_id uuid NOT NULL,
  attention_kind text NOT NULL,
  usefulness smallint NOT NULL CHECK (usefulness IN (-1, 1)),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, user_id, item_type, item_id),
  FOREIGN KEY (user_id, org_id) REFERENCES user_orgs(user_id, org_id) ON DELETE CASCADE
);
