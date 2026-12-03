-- The team-size tier a self-service team pays for (pmo_agents/billing/plans.py), set by the Stripe
-- webhook. It caps how many people the team can have: Small 3, Medium 10, Large 40. NULL means no
-- cap: teams billed by invoice, pilots, and teams on the first flat prices.
ALTER TABLE orgs ADD COLUMN plan_tier text CHECK (plan_tier IN ('small', 'medium', 'large'));
