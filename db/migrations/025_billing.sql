ALTER TABLE orgs ADD COLUMN stripe_customer_id text;
ALTER TABLE orgs ADD COLUMN stripe_subscription_id text;
ALTER TABLE orgs ADD COLUMN legacy_grace_period_ends_at timestamptz;
CREATE UNIQUE INDEX orgs_stripe_customer_uidx ON orgs (stripe_customer_id) WHERE stripe_customer_id IS NOT NULL;

CREATE TABLE agent_billing_plans (
  agent_name text PRIMARY KEY,
  stripe_price_id text NOT NULL,
  display_name text NOT NULL,
  monthly_price_cents integer NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
-- No UNIQUE on stripe_price_id: a price change in Stripe means inserting a new Price and updating
-- this row -- two agent_names briefly pointing at related historical prices during a transition
-- is not an error condition. No FK from agent_name to anything -- org_entitlements.agent_name is
-- already a bare text column with no referencing table, matching existing schema convention.

CREATE TABLE stripe_webhook_events (
  event_id text PRIMARY KEY,
  event_type text NOT NULL,
  processed_at timestamptz NOT NULL DEFAULT now()
);
