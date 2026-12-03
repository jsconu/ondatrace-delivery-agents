-- Billing exemption is now its own flag instead of riding on is_pilot. New pilots pay through
-- Stripe Checkout with a pilot promotion code (free for the pilot, then paid without redoing
-- anything); is_pilot keeps driving pilot setup and measurement. Every existing pilot keeps free
-- access until an operator moves it.
ALTER TABLE orgs ADD COLUMN billing_exempt boolean NOT NULL DEFAULT false;
UPDATE orgs SET billing_exempt = true WHERE is_pilot;

-- An exempt org that still pays by Stripe invoice (webapp.cli invoice-org). Kept apart from
-- stripe_subscription_id on purpose: that column drives agent entitlements, and an exempt org's
-- access is set by the operator, never by Stripe.
ALTER TABLE orgs ADD COLUMN invoice_subscription_id text;

-- The org's emailed Stripe invoices as last reported by webhook, so the Invoices page can list
-- them without calling Stripe.
CREATE TABLE org_invoices (
  stripe_invoice_id text PRIMARY KEY,
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  number text,
  status text NOT NULL,
  amount_due integer NOT NULL,
  amount_paid integer NOT NULL DEFAULT 0,
  currency text NOT NULL,
  due_at timestamptz,
  hosted_invoice_url text,
  overdue boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX org_invoices_org_idx ON org_invoices (org_id, created_at DESC);
