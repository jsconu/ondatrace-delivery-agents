-- Exact Work Signal classification reuse lookup.
-- Hash narrows the candidate set without indexing arbitrarily large message bodies; the query still
-- compares the full body after the hash match, so an MD5 collision cannot reuse a classification.
CREATE INDEX inbox_signal_reuse_lookup_idx
  ON inbox_messages(org_id, (md5(body)), created_at DESC)
  WHERE status='reviewed' AND source_state='current' AND access_mode<>'revoked';
