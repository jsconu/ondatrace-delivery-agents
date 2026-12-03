ALTER TABLE mcp_message_drafts ADD COLUMN jira_comparison text;
CREATE INDEX jira_date_request_by_finding ON mcp_message_drafts(finding_id, jira_comparison)
    WHERE jira_comparison IS NOT NULL AND status = 'accepted';

ALTER TABLE portfolio_findings ADD COLUMN jira_date_pair text, ADD COLUMN jira_last_difference_at timestamptz, ADD COLUMN jira_date_cycle integer NOT NULL DEFAULT 0;

CREATE TABLE jira_date_replies (
    request_id uuid PRIMARY KEY,
    finding_id uuid NOT NULL REFERENCES portfolio_findings(id) ON DELETE CASCADE,
    user_id uuid NOT NULL REFERENCES users(id),
    comparison text NOT NULL,
    outcome text NOT NULL CHECK (outcome IN ('jira','approved','explained')),
    reason text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX jira_date_reply_by_finding ON jira_date_replies(finding_id, comparison, recorded_at DESC);
