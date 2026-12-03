-- 009_user_consent.sql
-- Records each user's acceptance of the Terms of Use (webapp/terms.py), which discloses that
-- product-usage data is anonymized and analyzed to improve pmo-agents over time. Composite PK
-- mirrors user_orgs' per-grant shape -- one row per (user, terms_version), so a future terms
-- update (a bumped TERMS_VERSION) requires re-acceptance without losing the history of what a
-- user agreed to and when.

CREATE TABLE user_consents (
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  terms_version text NOT NULL,
  accepted_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, terms_version)
);
