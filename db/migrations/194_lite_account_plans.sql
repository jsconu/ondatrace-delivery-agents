-- Opt-in persistent Lite account state. No existing organization is migrated to Lite.
-- Dedicated table prevents billing_exempt legacy pilot/invoice semantics from being reused.
-- Paid subscription transitions are handled separately by verified Stripe webhooks.
CREATE TABLE IF NOT EXISTS org_account_plans (
  org_id uuid PRIMARY KEY REFERENCES orgs(id) ON DELETE CASCADE,
  plan text NOT NULL CHECK (plan IN ('free_individual', 'team')),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS org_account_plans_plan_idx ON org_account_plans(plan);
