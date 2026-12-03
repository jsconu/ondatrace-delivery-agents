-- Channel selection is an organization-wide choice; acknowledge stable channel IDs, not names
-- or counts, so a new channel resurfaces the notice without nagging about intentional exclusions.
CREATE TABLE slack_channel_reviews (
    org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    workspace_key text NOT NULL,
    channels jsonb NOT NULL DEFAULT '[]'::jsonb,
    acknowledged_ids text[] NOT NULL DEFAULT '{}',
    checked_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, workspace_key)
);
