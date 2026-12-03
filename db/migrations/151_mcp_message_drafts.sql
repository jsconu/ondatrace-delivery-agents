CREATE TABLE mcp_message_drafts (
    id uuid PRIMARY KEY,
    org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    finding_id uuid NOT NULL REFERENCES portfolio_findings(id) ON DELETE CASCADE,
    transport text NOT NULL CHECK (transport IN ('outlook', 'slack')),
    connection_id uuid NOT NULL,
    destination text NOT NULL,
    subject text NOT NULL,
    body text NOT NULL,
    status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','sending','accepted','uncertain')),
    external_message_id text,
    created_at timestamptz NOT NULL DEFAULT now(),
    sent_at timestamptz
);
