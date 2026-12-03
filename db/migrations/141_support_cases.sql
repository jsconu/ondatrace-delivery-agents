-- Human support records. Provider credentials and project-source copies do not belong here.
CREATE TABLE support_cases (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    reporter_id uuid REFERENCES users(id) ON DELETE SET NULL,
    request_id uuid NOT NULL,
    summary text NOT NULL CHECK (length(summary) BETWEEN 1 AND 180),
    description text NOT NULL CHECK (length(description) BETWEEN 1 AND 4000),
    priority text NOT NULL CHECK (priority IN ('normal','blocked','critical')),
    channel text NOT NULL CHECK (channel IN ('web','mcp')),
    created_at timestamptz NOT NULL,
    first_response_due_at timestamptz NOT NULL,
    first_human_response_at timestamptz,
    needs_reply_since timestamptz,
    response_due_at timestamptz NOT NULL,
    response_cycle integer NOT NULL DEFAULT 1 CHECK (response_cycle > 0),
    next_update_at timestamptz,
    resolved_at timestamptz,
    UNIQUE(org_id, reporter_id, request_id),
    CHECK (first_response_due_at = created_at + interval '24 hours')
);
CREATE INDEX support_cases_pending ON support_cases(response_due_at) WHERE needs_reply_since IS NOT NULL;
CREATE TABLE support_case_events (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    case_id uuid NOT NULL REFERENCES support_cases(id) ON DELETE CASCADE,
    actor_id uuid REFERENCES users(id) ON DELETE SET NULL,
    request_id uuid NOT NULL,
    kind text NOT NULL CHECK (kind IN ('created','customer_reply','human_response','resolved')),
    body text NOT NULL CHECK (length(body) BETWEEN 1 AND 4000),
    delivery_reference text,
    next_update_at timestamptz,
    recorded_at timestamptz NOT NULL,
    occurred_at timestamptz NOT NULL,
    UNIQUE(case_id, actor_id, request_id)
);
CREATE INDEX support_case_events_order ON support_case_events(case_id,recorded_at,id);
CREATE TABLE support_case_alerts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    case_id uuid NOT NULL REFERENCES support_cases(id) ON DELETE CASCADE,
    response_cycle integer NOT NULL,
    stage text NOT NULL,
    recipient text NOT NULL CHECK (recipient IN ('primary','backup')),
    attempts integer NOT NULL DEFAULT 0,
    next_attempt_at timestamptz NOT NULL,
    sent_at timestamptz,
    cancelled_at timestamptz,
    last_error text,
    UNIQUE(case_id,response_cycle,stage,recipient)
);
CREATE INDEX support_alerts_pending ON support_case_alerts(next_attempt_at)
    WHERE sent_at IS NULL AND cancelled_at IS NULL;
