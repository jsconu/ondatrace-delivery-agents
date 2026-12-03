-- 006_comms_draft_approver.sql
-- mark_draft_approved (connectors/tools.py) accepts an optional approved_by identifier for the
-- interim manual-approval step -- there's no approval UI yet, so this is the only record of who
-- approved a draft before send_comms_draft's fail-closed gate lets it through.
ALTER TABLE comms_drafts ADD COLUMN approved_by text;
