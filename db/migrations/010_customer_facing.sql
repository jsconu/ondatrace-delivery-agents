-- 010_customer_facing.sql
-- PM-interview-calibrated (2026-09-01): "will customers actually notice/feel this" was the
-- single dominant factor in real severity/triage/escalation judgment, above severity or blocking
-- impact. customer_facing lives on backlog_items (an LLM judgment call, same mechanism scope_fit
-- already uses) and reaches risk_register via the existing tasks.backlog_item_id join -- kept as
-- its own orthogonal boolean, not folded into severity itself.

ALTER TABLE backlog_items ADD COLUMN customer_facing boolean NOT NULL DEFAULT false;
ALTER TABLE risk_register ADD COLUMN customer_facing boolean NOT NULL DEFAULT false;
