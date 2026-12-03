CREATE TABLE mcp_meeting_actions (
    id uuid PRIMARY KEY,
    org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    finding_id uuid NOT NULL REFERENCES portfolio_findings(id) ON DELETE CASCADE,
    payload jsonb NOT NULL,
    status text NOT NULL CHECK (status IN ('creating','scheduled','partial','failed','uncertain')),
    meeting_id text,
    join_url text,
    invitations jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX mcp_meeting_actions_member_finding ON mcp_meeting_actions (org_id, user_id, finding_id, created_at DESC);
