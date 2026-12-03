-- Design partners: an operator gives a free account the Team plan (up to 5 people) for a fixed term, no card.
-- started_at is kept after the term so an account gets one term and the places taken can be counted.
-- Production migrations are run by hand.
ALTER TABLE orgs ADD COLUMN IF NOT EXISTS design_partner_started_at timestamptz;
ALTER TABLE orgs ADD COLUMN IF NOT EXISTS design_partner_ends_at timestamptz;
ALTER TABLE orgs ADD COLUMN IF NOT EXISTS design_partner_ended_at timestamptz;
