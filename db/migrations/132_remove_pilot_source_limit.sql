-- Pilot organizations may select any or all supported sources. Source-key validation and
-- authorization remain in pilot_setup.set_sources and each provider's connection flow.
ALTER TABLE orgs DROP CONSTRAINT IF EXISTS orgs_pilot_sources_check;
