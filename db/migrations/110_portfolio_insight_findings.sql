-- Findings decided by the portfolio reasoning pass (pmo_agents/portfolio_reasoning.py).
ALTER TABLE portfolio_findings DROP CONSTRAINT portfolio_findings_finding_type_check;
ALTER TABLE portfolio_findings ADD CONSTRAINT portfolio_findings_finding_type_check
  CHECK (finding_type IN (
    'cross_project_impact', 'resource_conflict', 'contradiction',
    'shared_risk', 'decision_needed', 'outcome_follow_up', 'source_recheck', 'portfolio_insight'
  ));
