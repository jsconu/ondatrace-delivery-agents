-- Phase 44: sitewide page feedback + this app's first admin-only concept (operator review page).

ALTER TABLE users ADD COLUMN is_operator boolean NOT NULL DEFAULT false;

CREATE TABLE page_feedback (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid REFERENCES users(id) ON DELETE SET NULL,
  user_email text NOT NULL,  -- snapshotted at submission time, so attribution survives even if
                             -- the user account is later deleted (ON DELETE SET NULL above)
  page_path text NOT NULL,
  message text NOT NULL,
  status text NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'reviewed')),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON page_feedback(status);
