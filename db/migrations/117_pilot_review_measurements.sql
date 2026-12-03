-- Self-reported pilot observations, separate from verified decision outcomes.
-- Follows the integrated migrations through 116.
CREATE TABLE pilot_review_measurements (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    item_type text NOT NULL CHECK (item_type IN ('finding','proposal','decision')),
    item_id uuid NOT NULL,
    request_id uuid NOT NULL,
    assessment text NOT NULL CHECK (assessment IN ('useful','not_useful','uncertain')),
    review_seconds integer CHECK (review_seconds BETWEEN 0 AND 86400),
    follow_through text NOT NULL CHECK (follow_through IN ('pending','helped','no_change','worse')),
    recorded_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (user_id,org_id) REFERENCES user_orgs(user_id,org_id) ON DELETE CASCADE,
    UNIQUE (org_id,user_id,request_id)
);
CREATE INDEX pilot_review_latest_idx
    ON pilot_review_measurements(org_id,user_id,item_type,item_id,id DESC);
