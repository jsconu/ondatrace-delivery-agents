-- 015_stakeholder_influence.sql
-- PM-interview-calibrated (2026-09-01): "communication cadence/depth should be driven by
-- influence/decision-power, not role/title." Nullable -- most stakeholders won't have this
-- captured on day one, same as most other optional charter fields.

ALTER TABLE project_stakeholders ADD COLUMN influence_level text
  CHECK (influence_level IN ('high', 'medium', 'low'));
