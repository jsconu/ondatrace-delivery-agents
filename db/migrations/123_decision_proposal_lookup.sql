-- Array statistics make batched proposal overlap selective to the planner.
-- Keep links in the decision record; this index stores identifiers only.
CREATE FUNCTION decision_proposal_keys(links jsonb) RETURNS text[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT COALESCE(array_agg(value #>> '{}'), '{}'::text[])
  FROM jsonb_array_elements(
    CASE WHEN jsonb_typeof(links)='array' THEN links ELSE '[]'::jsonb END
  ) AS item(value)
  WHERE jsonb_typeof(value)='string'
$$;

-- Read-heavy lookup: direct index maintenance avoids repeatedly searching a
-- large GIN pending list immediately after a batch of historical decisions.
CREATE INDEX decision_proposal_keys_idx ON decision_records
  USING gin (decision_proposal_keys(linked_change_proposal_ids))
  WITH (fastupdate=off);
