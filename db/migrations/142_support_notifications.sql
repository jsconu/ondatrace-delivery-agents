-- Idempotent, content-minimal customer notices. sent_at means provider acceptance, not inbox delivery.
CREATE TABLE support_case_notifications (
    event_id uuid PRIMARY KEY REFERENCES support_case_events(id) ON DELETE CASCADE,
    attempts integer NOT NULL DEFAULT 0,
    next_attempt_at timestamptz NOT NULL,
    sent_at timestamptz,
    cancelled_at timestamptz,
    last_error text
);
CREATE INDEX support_notifications_pending ON support_case_notifications(next_attempt_at)
    WHERE sent_at IS NULL AND cancelled_at IS NULL;
