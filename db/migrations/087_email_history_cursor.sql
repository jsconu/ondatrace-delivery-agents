-- Provider history cursors are separate from incomplete scan progress and display timestamps.
-- Existing connections bootstrap by replaying; no historical global cursor is trusted.
ALTER TABLE email_signal_sync_states ADD COLUMN completed_provider_state text;
COMMENT ON COLUMN email_signal_sync_states.completed_provider_state IS
    'Encrypted, organization/connection/owner/account-bound provider cursor from a completed evidence scan';
