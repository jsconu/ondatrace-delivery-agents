-- A real, CLI-only escape hatch from the billing-required block below: an org marked is_pilot
-- can use the whole product with no Stripe customer on file, for demo/pilot users who shouldn't
-- have to pay to try the product. Never settable via the web UI itself -- only
-- `python -m webapp.cli mark-pilot --org-id <id>`, matching every other admin action in this app.
ALTER TABLE orgs ADD COLUMN is_pilot boolean NOT NULL DEFAULT false;
