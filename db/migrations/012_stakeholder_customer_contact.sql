-- 012_stakeholder_customer_contact.sql
-- PM-interview-calibrated (2026-09-01): escalating a customer-facing problem means looping in
-- whoever owns the customer relationship first. This is the deferred half of the 010_customer_facing
-- finding -- a per-stakeholder flag Intake can capture and Comms Agent can read when drafting an
-- escalation, naming that person explicitly rather than a generic role.

ALTER TABLE project_stakeholders ADD COLUMN is_customer_contact boolean NOT NULL DEFAULT false;
