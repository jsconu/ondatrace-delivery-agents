"""A meeting citation's semantic identity survives the required raw-transcript discard.

Alias m. The database maintains a body hash and sticky Personal Source marker. This
fingerprint excludes processing counters/status/timestamps, not source identity/context.
"""
MEETING_REVISION_SQL = """encode(digest(jsonb_build_array(m.transcript_body_hash,m.source,
    m.external_id,m.title,m.occurred_at AT TIME ZONE 'UTC',m.attendees,m.source_url,
    m.project_id,m.owner_user_id,m.is_personal)::text,'sha256'),'hex')"""
