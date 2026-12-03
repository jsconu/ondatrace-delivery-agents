-- 090_execution_graph_shared_commitments.sql
-- Extend the reviewable Execution Graph with a conservative shared-commitment edge.
-- Inference requires two projects to carry the same normalized committed-delivery date from the
-- same source message. This is still a hypothesis until a person confirms it.

ALTER TABLE execution_graph_relationships
  DROP CONSTRAINT IF EXISTS execution_graph_relationships_relationship_type_check;
ALTER TABLE execution_graph_relationships
  ADD CONSTRAINT execution_graph_relationships_relationship_type_check
  CHECK (relationship_type IN ('dependency', 'shared_resource', 'shared_commitment'));
