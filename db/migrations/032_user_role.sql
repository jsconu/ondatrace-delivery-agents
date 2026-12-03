-- 032_user_role.sql
-- Backs the first-login role questionnaire (Phase 52): a soft, skippable nudge (not a hard gate
-- like Terms of Use) checked once inside login_submit/signup_submit. NULL means "not asked yet";
-- 'skipped' means "asked and declined" -- either way it only ever prompts once.
ALTER TABLE users ADD COLUMN role_category text CHECK (role_category IN (
  'ceo_founder', 'svp_vp', 'portfolio_manager', 'project_manager', 'team_member', 'other', 'skipped'
));
