"""Who may read a stored source message (inbox_messages), and so who may see what rests on it.

A message pulled from one person's connected email or calendar is personal: only that person may
read its text. Shared messages default to the organization; explicit reader grants or revocation
narrow that audience. Every derived item intersects the audiences of all its evidence.

Ownership is recorded when a message is written (inbox_messages.is_personal / owner_user_id,
migration 069): the email and calendar syncs pass the connecting user to
connectors.tools.insert_inbox_message_from_external. A personal message whose owner is gone has no
owner, so it is readable by no one rather than by everyone.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TypeVar

K = TypeVar("K")

EVERYONE = None        # Readers value: every member may see it

# SQL counterpart for current-source queues/counts. Alias must be m; bind named org/viewer.
# Keep counts under the same boundary as message_readers, including an orphaned personal owner.
# Queue consumers still call can_read_messages before releasing source text or accepting a write.
CURRENT_MESSAGE_READER_SQL = """
    m.org_id = %(org)s AND m.source_state = 'current'
    AND EXISTS (SELECT 1 FROM user_orgs reader WHERE reader.org_id=m.org_id AND reader.user_id=%(viewer)s)
    AND (NOT m.is_personal OR m.owner_user_id=%(viewer)s)
    AND (m.access_mode='org' OR (m.access_mode='restricted' AND EXISTS (
        SELECT 1 FROM source_access_grants g
        WHERE g.org_id=m.org_id AND g.message_id=m.id AND g.user_id=%(viewer)s)))
"""


def can_see(item_readers: frozenset[str] | None, viewer_user_id: str) -> bool:
    return item_readers is EVERYONE or str(viewer_user_id) in item_readers



def intersect_readers(values: Iterable[frozenset[str] | None]) -> frozenset[str] | None:
    restricted = [v for v in values if v is not EVERYONE]
    return frozenset.intersection(*restricted) if restricted else EVERYONE


def message_readers(conn, org_id: str, message_ids: list[str], *, before_retirement: bool = False) -> dict[str, frozenset[str] | None]:
    """Effective source audience. Revocations and membership removals take effect on every read.

    before_retirement: who could read it before it was edited, deleted or withdrawn -- only for the
    generic recheck notice that a suggestion resting on it has gone (source_rechecks.py), never for
    showing its text. A withdrawn shared source keeps no record of its old readers, so that falls
    back to the org owners, who manage source access; a personal source stays its owner's."""
    if not message_ids:
        return {}
    rows = conn.execute(
        'SELECT m.id, m.is_personal, m.owner_user_id, m.access_mode, m.source_state, '
        "CASE WHEN m.external_source = 'host_evidence' THEN EXISTS (SELECT 1 FROM host_evidence_submissions h "
        "WHERE m.is_personal AND h.user_id=m.owner_user_id AND h.org_id=m.org_id AND h.id::text=m.external_id "
        "AND h.deleted_at IS NULL AND h.expires_at > now()) "
        "ELSE true END AS source_available, "
        'EXISTS (SELECT 1 FROM user_orgs own WHERE own.org_id = m.org_id AND own.user_id = m.owner_user_id) AS owner_current, '
        "COALESCE(array_agg(g.user_id::text) FILTER (WHERE uo.user_id IS NOT NULL), '{}') AS granted "
        'FROM inbox_messages m LEFT JOIN source_access_grants g ON g.message_id = m.id AND g.org_id = m.org_id '
        'LEFT JOIN user_orgs uo ON uo.org_id = m.org_id AND uo.user_id = g.user_id '
        'WHERE m.org_id = %s AND m.id = ANY(%s::uuid[]) GROUP BY m.id', (org_id, message_ids),
    ).fetchall()
    owners = None
    out = {}
    for r in rows:
        if not r["source_available"]:
            out[str(r["id"])] = frozenset()
            continue
        audience = EVERYONE if r['access_mode'] == 'org' else frozenset(r['granted']) if r['access_mode'] == 'restricted' else frozenset()
        if before_retirement and r['access_mode'] == 'revoked':
            if r['is_personal']:
                audience = EVERYONE  # narrowed to the owner below
            else:
                if owners is None:
                    owners = frozenset(str(o['user_id']) for o in conn.execute(
                        'SELECT user_id FROM user_orgs WHERE org_id = %s AND is_owner', (org_id,)).fetchall())
                audience = owners
        if r['source_state'] != 'current' and not before_retirement:
            audience = frozenset()
        if r['is_personal']:
            owner = frozenset([str(r['owner_user_id'])]) if r['owner_user_id'] and r['owner_current'] else frozenset()
            audience = intersect_readers([audience, owner])
        out[str(r['id'])] = audience
    return out


def can_read_messages(conn, org_id: str, viewer_user_id: str, message_ids: list[str]) -> bool:
    audiences = message_readers(conn, org_id, message_ids)
    return can_see(intersect_readers(audiences.get(str(mid), frozenset()) for mid in message_ids), viewer_user_id)


def evidence_readers(conn, org_id: str, refs: list[dict] | None) -> frozenset[str] | None:
    """Effective audience of one derived item backed by source references (see `audiences`)."""
    return audiences(conn, org_id, {0: refs})[0]


def message_ref(ref: dict) -> str | None:
    """The source message a reference cites, under either of the two keys references use."""
    mid = ref.get("message_id") or ref.get("inbox_message_id")
    return str(mid) if mid else None


def _is_uuid(value) -> bool:
    import uuid
    try:
        uuid.UUID(str(value))
        return bool(value)
    except ValueError:
        return False


def audiences(conn, org_id: str, refs_by_item: Mapping[K, Iterable[dict] | None], *,
              takeaway: bool = False) -> dict[K, frozenset[str] | None]:
    """Who may see each derived item, given the source references it rests on. The one place the
    Personal Source rule is applied to evidence: callers pass every item at once and get each one's
    audience back, EVERYONE (None) or the set of members who may see it.

    Each reference narrows the audience by what it cites:
    - a source message: its current audience (message_readers); an edited version fails closed;
    - a meeting: its transcript's owner, or everyone for an organization transcript;
    - an imported task source: the message it came from, if any, otherwise everyone;
    - a follow-up review: its requester when personal;
    - copied source text with nothing to check it against: no one;
    - the marker left when someone accepted a fact from their own sources: nothing, it's released.
    Anything cited that can't be found in this organization fails closed. References citing nothing
    (a link, an excerpt of shared data) don't narrow. Queries are one per kind for the whole batch.

    takeaway=True: who may see the item's takeaway (what changed, project, severity, where it came
    from) rather than its sources. The same, except that a project manager's own source whose
    takeaways are shared (leader_sharing) also admits the organization's leaders, unless the text
    quoted from it is sensitive. It never widens a source nobody may read (revoked, edited, or its
    owner gone). Whoever isn't in the plain audience must never be shown the source text.
    """
    refs = {item: [r for r in (item_refs or []) if isinstance(r, dict)] for item, item_refs in refs_by_item.items()}
    every = [r for rs in refs.values() for r in rs]

    task_ids = sorted({str(r["task_source_id"]) for r in every if _is_uuid(r.get("task_source_id"))})
    task_sources = {str(t["id"]): t for t in conn.execute(
        "SELECT ts.id, COALESCE(ts.source_message_id, ts.inbox_message_id) AS message_id FROM task_sources ts "
        "JOIN tasks t ON t.id = ts.task_id JOIN projects p ON p.id = t.project_id "
        "WHERE p.org_id = %s AND ts.id = ANY(%s::uuid[])", (org_id, task_ids)).fetchall()} if task_ids else {}
    message_ids = sorted({m for m in (message_ref(r) for r in every) if m}
                         | {str(t["message_id"]) for t in task_sources.values() if t["message_id"]})
    by_message = message_readers(conn, org_id, message_ids)
    stale = stale_source_versions(conn, org_id, every)
    by_meeting = meeting_readers(conn, org_id, sorted({str(r["meeting_id"]) for r in every if r.get("meeting_id")}))
    review_ids = sorted({str(r["follow_up_review_id"]) for r in every if r.get("follow_up_review_id")})
    reviews = {str(r["id"]): r for r in conn.execute(
        "SELECT id, is_personal, CASE WHEN EXISTS (SELECT 1 FROM user_orgs uo WHERE uo.org_id = f.org_id "
        "AND uo.user_id = f.requested_by_user_id) THEN requested_by_user_id END AS requester "
        "FROM follow_up_reviews f WHERE f.org_id = %s AND f.id = ANY(%s::uuid[])", (org_id, review_ids)).fetchall()} if review_ids else {}

    shared_messages, shared_meetings, leader_ids = set(), set(), frozenset()
    if takeaway:
        from pmo_agents import leader_sharing
        leader_ids = leader_sharing.leaders(conn, org_id)
        if leader_ids:
            shared_messages = leader_sharing.shared_messages(
                conn, org_id, [m for m, a in by_message.items() if a])
            shared_meetings = leader_sharing.shared_meetings(
                conn, org_id, [m for m, a in by_meeting.items() if a])

    def widened(audience, shared: bool, ref: dict):
        # Leaders see a shared source's takeaway, unless what's quoted from it is sensitive.
        if not (shared and audience):  # EVERYONE already, or nobody may read it: never widened
            return audience
        from pmo_agents import leader_sharing
        return audience if leader_sharing.sensitive(ref.get("excerpt")) else audience | leader_ids

    def narrowing(ref: dict) -> list[frozenset[str] | None]:
        if ref.get("kind") == ACCEPTED_FROM_OWN_SOURCES:
            return []
        out = []
        mid = message_ref(ref)
        if mid:
            out.append(frozenset() if mid in stale else
                       widened(by_message.get(mid, frozenset()), mid in shared_messages, ref))
        if ref.get("meeting_id"):
            meeting = str(ref["meeting_id"])
            out.append(frozenset() if meeting in stale else
                       widened(by_meeting.get(meeting, frozenset()), meeting in shared_meetings, ref))
        if ref.get("task_source_id"):
            task = task_sources.get(str(ref["task_source_id"]))
            out.append(frozenset() if task is None else
                       widened(by_message.get(str(task["message_id"]), frozenset()),
                               str(task["message_id"]) in shared_messages, ref) if task["message_id"] else EVERYONE)
        if ref.get("follow_up_review_id"):
            review = reviews.get(str(ref["follow_up_review_id"]))
            out.append(frozenset() if review is None else EVERYONE if not review["is_personal"] else
                       frozenset([str(review["requester"])]) if review["requester"] else frozenset())
        if not out and ref.get("body"):
            out.append(frozenset())  # copied text whose source can't be checked
        return out

    return {item: intersect_readers(a for r in rs for a in narrowing(r)) for item, rs in refs.items()}


def stale_source_versions(conn, org_id: str, refs: list[dict]) -> set[str]:
    """Explicit body versions fail closed; legacy unversioned references keep their rules.

    One batch query only when versioned citations exist. This checks identity of
    support, not whether a source assertion is true.
    """
    from pmo_agents.source_facts import body_hash
    expected = [(str(r.get('inbox_message_id') or r.get('message_id')), r['source_body_hash'])
                for r in refs if isinstance(r, dict) and r.get('source_body_hash')
                and (r.get('inbox_message_id') or r.get('message_id'))]
    from pmo_agents.meeting_source_versions import MEETING_REVISION_SQL
    meeting_versions = [(str(r['meeting_id']), r['meeting_source_revision']) for r in refs
                        if isinstance(r, dict) and r.get('meeting_id') and r.get('meeting_source_revision')]
    current = {str(r['id']): r['revision'] for r in conn.execute(
        f'SELECT m.id,{MEETING_REVISION_SQL} AS revision FROM meeting_records m '
        'WHERE m.org_id=%s AND m.id=ANY(%s::uuid[])',
        (org_id, sorted({mid for mid,_ in meeting_versions}))).fetchall()} if meeting_versions else {}
    stale = {mid for mid,revision in meeting_versions if current.get(mid) != revision}
    if not expected:
        return stale
    bodies = {str(r['id']): body_hash(r['body']) for r in conn.execute(
        'SELECT id,body FROM inbox_messages WHERE org_id=%s AND id=ANY(%s::uuid[])',
        (org_id, sorted({mid for mid, _ in expected}))).fetchall()}
    return stale | {mid for mid, version in expected if bodies.get(mid) != version}


def can_read_evidence_refs(conn, org_id: str, viewer_user_id: str, refs: list[dict] | None) -> bool:
    """Whether this viewer belongs to the effective audience of the derived evidence."""
    return can_see(evidence_readers(conn, org_id, refs), viewer_user_id)


def evidence_is_org_readable(conn, org_id: str, refs: list[dict] | None) -> bool:
    """True only when the evidence is safe to embed in an organization-wide shared artifact."""
    return evidence_readers(conn, org_id, refs) is EVERYONE


ACCEPTED_FROM_OWN_SOURCES = "accepted_from_own_sources"


def release_own_evidence(conn, org_id: str, refs: list[dict] | None, accepted_by: str,
                         proposal_id: str | None = None) -> list[dict]:
    """The evidence for a project record a person accepted from a suggestion (state_change_execution).

    A project manager's own email, calendar and meeting sources stay theirs, but the project facts they
    accept from them belong to the project (decided 2026-10-12): each of the accepter's own personal
    sources is replaced by a marker naming who accepted it, so the record is visible to the
    organization while the source's text, sender and quotes are not. The accepter can still open the
    source through the suggestion itself. Shared sources, and anyone else's, are kept as they are, so a
    restricted source keeps its restriction whoever accepts."""
    refs = [r for r in (refs or []) if isinstance(r, dict)]
    message_ids = sorted({str(r.get("message_id") or r.get("inbox_message_id"))
                          for r in refs if r.get("message_id") or r.get("inbox_message_id")})
    meeting_ids = sorted({str(r["meeting_id"]) for r in refs if r.get("meeting_id")})
    own_messages = {str(r["id"]) for r in conn.execute(
        "SELECT id FROM inbox_messages WHERE org_id = %s AND id = ANY(%s::uuid[]) AND is_personal "
        "AND owner_user_id = %s", (org_id, message_ids, accepted_by)).fetchall()} if message_ids else set()
    own_meetings = {str(r["id"]) for r in conn.execute(
        "SELECT id FROM meeting_records WHERE org_id = %s AND id = ANY(%s::uuid[]) AND owner_user_id = %s",
        (org_id, meeting_ids, accepted_by)).fetchall()} if meeting_ids else set()
    out, marked = [], False
    for ref in refs:
        message_id = str(ref.get("message_id") or ref.get("inbox_message_id") or "")
        if message_id in own_messages or str(ref.get("meeting_id") or "") in own_meetings:
            if not marked:
                out.append({"kind": ACCEPTED_FROM_OWN_SOURCES, "accepted_by": str(accepted_by),
                            **({"proposal_id": str(proposal_id)} if proposal_id else {})})
                marked = True
            continue
        out.append(ref)
    return out


def set_message_access(conn, org_id: str, message_id: str, *, actor_user_id: str,
                       mode: str, reader_user_ids: list[str] | None = None) -> None:
    """An org owner controls shared-source restrictions; personal ownership cannot be delegated.

    This records local restrictions, not a claim that upstream provider permission was verified.
    Connector adapters must synchronize authoritative ACLs before treating private containers as shared.
    """
    import json
    import uuid
    if mode not in ('org', 'restricted', 'revoked'):
        raise ValueError('invalid source access mode')
    ids = sorted({str(uuid.UUID(str(i))) for i in reader_user_ids or []})
    with conn.transaction():
        row = conn.execute('SELECT m.*, uo.is_owner FROM inbox_messages m JOIN user_orgs uo ON uo.org_id = m.org_id '
                           'AND uo.user_id = %s WHERE m.org_id = %s AND m.id = %s FOR UPDATE OF m',
                           (actor_user_id, org_id, message_id)).fetchone()
        if row is None or (row['is_personal'] and str(row['owner_user_id']) != actor_user_id) or (not row['is_personal'] and not row['is_owner']):
            raise ValueError('source access is unavailable')
        if row['is_personal'] and any(i != str(row['owner_user_id']) for i in ids):
            raise ValueError('personal source ownership cannot be shared through access grants')
        members = conn.execute('SELECT user_id FROM user_orgs WHERE org_id = %s AND user_id = ANY(%s::uuid[])', (org_id, ids)).fetchall()
        if len(members) != len(ids):
            raise ValueError('all readers must belong to this organization')
        conn.execute('DELETE FROM source_access_grants WHERE org_id = %s AND message_id = %s', (org_id, message_id))
        for user_id in ids if mode == 'restricted' else []:
            conn.execute('INSERT INTO source_access_grants (org_id, message_id, user_id) VALUES (%s, %s, %s)', (org_id, message_id, user_id))
        conn.execute('UPDATE inbox_messages SET access_mode = %s WHERE org_id = %s AND id = %s', (mode, org_id, message_id))
        conn.execute('INSERT INTO source_access_events (org_id, message_id, actor_user_id, mode, reader_user_ids) '
                     'VALUES (%s, %s, %s, %s, %s::jsonb)', (org_id, message_id, actor_user_id, mode, json.dumps(ids if mode == "restricted" else [])))


def access_controls(conn, org_id: str, actor_user_id: str) -> dict:
    """Metadata only: never expose body, author, URL or inferred labels in access administration."""
    rows = conn.execute(
        "SELECT m.id, m.source, m.created_at, m.access_mode, m.is_personal, m.source_state, "
        "COALESCE(array_agg(g.user_id::text) FILTER (WHERE g.user_id IS NOT NULL), '{}') AS reader_ids "
        "FROM inbox_messages m JOIN user_orgs uo ON uo.org_id = m.org_id AND uo.user_id = %s "
        "LEFT JOIN source_access_grants g ON g.org_id = m.org_id AND g.message_id = m.id "
        "WHERE m.org_id = %s AND ((m.is_personal AND m.owner_user_id = uo.user_id) OR (NOT m.is_personal AND uo.is_owner)) "
        "GROUP BY m.id ORDER BY m.created_at DESC, m.id LIMIT 100", (actor_user_id, org_id),
    ).fetchall()
    members = conn.execute("SELECT u.id, u.email FROM users u JOIN user_orgs uo ON uo.user_id = u.id "
                           "WHERE uo.org_id = %s ORDER BY u.email", (org_id,)).fetchall()
    return {"source_controls": [dict(r) for r in rows], "source_members": [dict(r) for r in members]}



def meeting_readers(conn, org_id: str, meeting_ids: list[str]) -> dict[str, frozenset[str] | None]:
    """Effective audience for meeting evidence.

    Manual/org-provided transcripts have no owner and remain organization-readable. A transcript
    retrieved through one person's delegated connection is personal until a source-native ACL
    adapter proves a wider audience. If that owner leaves the organization, access fails closed.
    """
    if not meeting_ids:
        return {}
    rows = conn.execute(
        "SELECT m.id, m.owner_user_id, m.is_personal, "
        "EXISTS (SELECT 1 FROM user_orgs uo WHERE uo.org_id = m.org_id "
        "AND uo.user_id = m.owner_user_id) AS owner_current "
        "FROM meeting_records m WHERE m.org_id = %s AND m.id = ANY(%s::uuid[])",
        (org_id, meeting_ids),
    ).fetchall()
    out = {}
    for row in rows:
        if row["owner_user_id"] is None and not row["is_personal"]:
            out[str(row["id"])] = EVERYONE
        elif row["owner_current"]:
            out[str(row["id"])] = frozenset([str(row["owner_user_id"])])
        else:
            out[str(row["id"])] = frozenset()
    return out

