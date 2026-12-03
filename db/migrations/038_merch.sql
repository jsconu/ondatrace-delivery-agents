-- Merchandise: theme-matched items, either bought anytime (Stripe Checkout, one-time payment) or
-- earned free the first time a user wins a level's quest (see webapp/routes/quest.py). One
-- unified catalog/order model for both, per the user's own confirmed scope -- only price_cents
-- (real for a purchase, 0 for a claimed reward) and source distinguish the two paths.

-- A saved shipping address on the account, collected once and reused for every future order/claim
-- (confirmed with the user) -- the first real personal-data field this app has ever collected
-- beyond email and an optional self-reported role.
ALTER TABLE users ADD COLUMN shipping_name text;
ALTER TABLE users ADD COLUMN shipping_address_line1 text;
ALTER TABLE users ADD COLUMN shipping_address_line2 text;
ALTER TABLE users ADD COLUMN shipping_city text;
ALTER TABLE users ADD COLUMN shipping_state text;
ALTER TABLE users ADD COLUMN shipping_postal_code text;
ALTER TABLE users ADD COLUMN shipping_country text;

-- Self-seeding catalog (mirrors gamification/badges.py's own BADGE_CATALOG pattern) -- the
-- MERCH_CATALOG Python constant is the single source of truth, upserted on every call rather than
-- needing a separate one-time setup script. pod_variant_id is the print-on-demand vendor's own
-- catalog variant id for this exact product -- a real placeholder until the user has a real
-- Printful account and fills in scripts/merch_pod_variants.json (mirrors billing_plans.json's own
-- precedent: a gitignored file with real vendor ids, a committed .example showing the shape).
CREATE TABLE merch_products (
  key text PRIMARY KEY,
  name text NOT NULL,
  theme text,  -- NULL = a generic, non-theme item
  price_cents integer NOT NULL,
  pod_variant_id text,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE merch_orders (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  product_key text NOT NULL REFERENCES merch_products(key),
  source text NOT NULL CHECK (source IN ('purchase', 'level_reward')),
  level integer,  -- only set when source = 'level_reward' -- which level earned this
  price_cents_paid integer NOT NULL DEFAULT 0,
  stripe_checkout_session_id text,
  shipping_name text NOT NULL,
  shipping_address_line1 text NOT NULL,
  shipping_address_line2 text,
  shipping_city text NOT NULL,
  shipping_state text NOT NULL,
  shipping_postal_code text NOT NULL,
  shipping_country text NOT NULL,
  -- 'pending' (needs an operator to submit it), 'submitted' (sent to the print-on-demand vendor,
  -- real money/production now committed), 'shipped' (marked done -- manual for this pass; real
  -- Printful shipment-status webhooks are a real, named, deferred enhancement, not solved here),
  -- 'failed' (the vendor rejected the submit attempt -- stays actionable, never silently dropped).
  fulfillment_status text NOT NULL DEFAULT 'pending'
    CHECK (fulfillment_status IN ('pending', 'submitted', 'shipped', 'failed')),
  pod_order_id text,
  fulfillment_error text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER trg_merch_orders_updated BEFORE UPDATE ON merch_orders
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();
CREATE INDEX ON merch_orders(user_id);
CREATE INDEX ON merch_orders(fulfillment_status);
-- At most one free-reward claim per (user, level) -- the real, DB-level guard against
-- double-claiming, defense in depth alongside the application-level check in tools.py.
CREATE UNIQUE INDEX merch_orders_one_reward_per_level_uidx ON merch_orders(user_id, level) WHERE source = 'level_reward';
