"""Stream eligible history with bounded retained candidates and prompt size.

Authorization precedes selection. This deliberately trades database scan work for
recall; incremental/indexed retrieval is a later optimization, not a hidden cutoff.
"""
from uuid import uuid4

from pmo_agents.reasoning_retrieval import anchors, select_evidence, terms
from pmo_agents.source_access import EVERYONE, can_see, message_readers


def retrieve(conn, org_id, audience, *, max_messages, max_chars):
    fresh, past = [], []
    capacity = max_messages * 4
    projects, words = set(), set()

    def score(row):
        return (20 * len(projects & {p.casefold() for p in row['projects']})
                + min(12, len(words & terms(row['body']))))

    # A server cursor bounds fetched rows; all history remains eligible. Source
    # audiences are resolved afresh per batch, without a cross-viewer cache.
    with conn.cursor(name='memory_' + uuid4().hex) as cursor:
        cursor.execute(
            'SELECT m.id,m.source,m.author,m.body,COALESCE(m.occurred_at,m.created_at) AS at, '
            'ARRAY(SELECT p.project_name FROM project_evidence_links l JOIN projects p ON p.id=l.project_id '
            'WHERE l.inbox_message_id=m.id AND p.org_id=m.org_id ORDER BY p.project_name) AS projects '
            "FROM inbox_messages m WHERE m.org_id=%s AND m.source_state='current' AND m.access_mode<>'revoked' "
            "AND (%s OR (NOT m.is_personal AND m.access_mode='org')) "
            'ORDER BY COALESCE(m.occurred_at,m.created_at) DESC,m.id',
            (org_id, audience != 'org'),
        )
        while rows := cursor.fetchmany(250):
            readers = message_readers(conn, org_id, [str(r['id']) for r in rows])
            for row in rows:
                allowed = readers.get(str(row['id']), frozenset())
                if not (allowed is EVERYONE if audience == 'org' else can_see(allowed, audience)):
                    continue
                row = {**row, 'everyone': allowed is EVERYONE}
                if len(fresh) < capacity:
                    fresh.append(row)
                    if len(fresh) == capacity:
                        projects, words = anchors(fresh[:max(1, max_messages * 3 // 5)])
                elif score(row) > 0:
                    past.append(row)
            # Keep the best older candidates; never retain the full history.
            past = sorted(past, key=lambda r: (score(r), r['at'], str(r['id'])), reverse=True)[:capacity]
    candidates = sorted(fresh + past, key=lambda r: (r['at'], str(r['id'])), reverse=True)
    return select_evidence(candidates, max_messages=max_messages, max_chars=max_chars)
