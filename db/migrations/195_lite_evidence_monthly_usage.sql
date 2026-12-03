-- Monthly Lite submission usage survives private evidence deletion/retention expiry.
-- Contains counts only, never observation text, and belongs to the organization.
CREATE TABLE IF NOT EXISTS lite_evidence_monthly_usage (
    org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    month_start date NOT NULL,
    submission_count integer NOT NULL DEFAULT 0 CHECK (submission_count >= 0),
    PRIMARY KEY (org_id, month_start)
);
