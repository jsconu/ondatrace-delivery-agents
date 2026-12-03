-- 148_mcp_audit_quota_rollout.sql
-- MCP-03, MCP-04 and the named-customer part of MCP-05 (docs/implementation/mcp-hardening-and-apps-backlog-2026-11-06.md).
--
-- 1. mcp_audit_events: one durable row per assistant tool call, traceable to a grant and a person, that
--    never holds the call's arguments (only a keyed hash) or any source text (pmo_agents/mcp_audit.py).
-- 2. mcp_quota_counters: shared fixed-window counters, so every web instance and worker counts the same
--    calls (pmo_agents/mcp_quota.py).
-- 3. mcp_rollout_orgs / mcp_rollout_log: which named customer organizations may use assistants while the
--    global `mcp` pilot switch stays paused (pmo_agents/mcp_rollout.py).

CREATE TABLE mcp_audit_events (
  id bigserial PRIMARY KEY,
  occurred_at timestamptz NOT NULL DEFAULT now(),
  request_id uuid NOT NULL,
  transport text NOT NULL CHECK (transport IN ('http', 'stdio')),
  -- Deleting a person or a grant keeps the event but drops the link to them (subject-rights deletion);
  -- deleting an organization deletes its events.
  grant_id uuid REFERENCES mcp_grants(id) ON DELETE SET NULL,
  user_id uuid REFERENCES users(id) ON DELETE SET NULL,
  org_id uuid REFERENCES orgs(id) ON DELETE CASCADE,
  tool text NOT NULL,
  -- HMAC of the canonical arguments. Lets an investigator see that two calls were identical without
  -- ever storing what they said.
  args_hash text CHECK (args_hash IS NULL OR length(args_hash) = 64),
  outcome text NOT NULL CHECK (outcome IN ('success', 'rejected', 'denied', 'failed', 'rate_limited', 'replayed')),
  error_category text,
  latency_ms integer NOT NULL CHECK (latency_ms >= 0),
  proposal_id uuid,
  -- Same grant-or-person, tool and arguments seen in the previous hour.
  is_retry boolean NOT NULL DEFAULT false,
  quota_rule text
);
CREATE INDEX mcp_audit_org_time_idx ON mcp_audit_events (org_id, occurred_at DESC);
CREATE INDEX mcp_audit_grant_time_idx ON mcp_audit_events (grant_id, occurred_at DESC);
CREATE INDEX mcp_audit_user_time_idx ON mcp_audit_events (user_id, occurred_at DESC);
CREATE INDEX mcp_audit_replay_idx ON mcp_audit_events (user_id, tool, args_hash, occurred_at DESC)
  WHERE args_hash IS NOT NULL;
CREATE INDEX mcp_audit_time_idx ON mcp_audit_events (occurred_at);

-- Audit rows are append-only. The only change allowed is the foreign key clearing a person or grant link
-- when that person or grant is deleted; everything else is rejected. Retention and organization deletion
-- remove whole rows.
CREATE FUNCTION mcp_audit_events_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (NEW.id, NEW.occurred_at, NEW.request_id, NEW.transport, NEW.org_id, NEW.tool, NEW.args_hash, NEW.outcome,
      NEW.error_category, NEW.latency_ms, NEW.proposal_id, NEW.is_retry, NEW.quota_rule)
     IS DISTINCT FROM
     (OLD.id, OLD.occurred_at, OLD.request_id, OLD.transport, OLD.org_id, OLD.tool, OLD.args_hash, OLD.outcome,
      OLD.error_category, OLD.latency_ms, OLD.proposal_id, OLD.is_retry, OLD.quota_rule)
     OR (NEW.user_id IS NOT NULL AND NEW.user_id IS DISTINCT FROM OLD.user_id)
     OR (NEW.grant_id IS NOT NULL AND NEW.grant_id IS DISTINCT FROM OLD.grant_id) THEN
    RAISE EXCEPTION 'mcp_audit_events rows cannot be changed';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER mcp_audit_events_append_only BEFORE UPDATE ON mcp_audit_events
  FOR EACH ROW EXECUTE FUNCTION mcp_audit_events_append_only();

-- One row per (counted subject, rule, time window). Incremented with a single atomic upsert, so any number
-- of instances share one count.
CREATE TABLE mcp_quota_counters (
  subject text NOT NULL,
  rule text NOT NULL,
  window_start timestamptz NOT NULL,
  attempts integer NOT NULL DEFAULT 0,
  PRIMARY KEY (subject, rule, window_start)
);
CREATE INDEX mcp_quota_counters_window_idx ON mcp_quota_counters (window_start);

-- Named customers allowed to use assistants. Only meaningful while the `mcp` pilot feature is paused;
-- when it is unpaused for everyone these rows are ignored.
CREATE TABLE mcp_rollout_orgs (
  org_id uuid PRIMARY KEY REFERENCES orgs(id) ON DELETE CASCADE,
  enabled_at timestamptz NOT NULL DEFAULT now(),
  enabled_by text NOT NULL,
  note text,
  -- Read-first: suggestions are a separate, deliberate step for each customer.
  allow_suggest boolean NOT NULL DEFAULT false,
  -- NULL: every member of the organization. Otherwise only these people (the designated pilot users).
  allowed_user_ids uuid[],
  expires_at timestamptz,
  disabled_at timestamptz,
  disabled_reason text
);

CREATE TABLE mcp_rollout_log (
  id bigserial PRIMARY KEY,
  org_id uuid NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
  occurred_at timestamptz NOT NULL DEFAULT now(),
  actor text NOT NULL,
  action text NOT NULL CHECK (action IN ('enable', 'update', 'disable')),
  detail jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX mcp_rollout_log_org_idx ON mcp_rollout_log (org_id, occurred_at DESC);
