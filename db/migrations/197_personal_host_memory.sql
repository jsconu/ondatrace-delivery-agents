-- Earlier Lite and Solo releases marked these project copies as organization-readable.
-- Copy ownership from the original submission, never from the current plan or workspace owner.
-- A missing original has no reader. Older inbox-only submissions remain inbox-only.
UPDATE inbox_messages AS m
SET is_personal = true,
    owner_user_id = (SELECT h.user_id FROM host_evidence_submissions AS h
                     WHERE h.org_id = m.org_id AND h.id::text = m.external_id)
WHERE m.external_source = 'host_evidence' AND NOT m.is_personal;

-- Counts and a digest only. A retried report can arrive after the user switched review audiences.
CREATE TABLE IF NOT EXISTS host_review_receipts (
    org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    request_id uuid NOT NULL,
    digest text NOT NULL,
    result jsonb NOT NULL,
    PRIMARY KEY (org_id, user_id, request_id)
);
