-- Solo ($19 a month): one person, no project cap. Lite with the project limit lifted.
-- Production migrations are run by hand.
ALTER TABLE org_account_plans DROP CONSTRAINT IF EXISTS org_account_plans_plan_check;
ALTER TABLE org_account_plans
  ADD CONSTRAINT org_account_plans_plan_check CHECK (plan IN ('free_individual', 'solo', 'team'));
