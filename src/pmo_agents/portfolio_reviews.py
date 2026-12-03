"""Frozen portfolio meeting records. Preparation uses saved state, never a model.

Drafts belong to their preparer. Publication is an explicit web confirmation of the exact
snapshot; it grants no project approval or extra source access. Every read/export intersects
the saved evidence with current access and source versions. A correction is a new revision.
"""
from __future__ import annotations

import hashlib
import json
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from uuid import UUID, uuid4

from pmo_agents import source_access

MAX_PROJECTS = 50
MAX_ITEMS = 20
NOTICE = ("Prepared from saved records; source sync and analysis may be older. Includes up to 50 projects "
          "and 20 items per section, using organization-shared evidence only. Personal and restricted "
          "sources remain in Today. Changed, removed or inaccessible evidence is omitted on reopening. "
          "An empty section does not certify that no risks or decisions exist.")
_TABLES = {"finding": "portfolio_findings", "proposal": "state_change_proposals",
           "decision": "decision_records", "follow_up": "follow_up_reviews"}
_VOLATILE = {"updated_at", "first_observed_at", "last_observed_at", "last_seen_at", "process_attempts"}
_REF_KEYS = {"kind", "message_id", "inbox_message_id", "source_body_hash", "meeting_id", "meeting_source_revision",
             "task_source_id", "follow_up_review_id", "accepted_by", "proposal_id"}
_METADATA_COLUMNS = "id,org_id,series_id,revision,title,period_start,period_end,prepared_at,prepared_by_label,published_at,snapshot_hash"


def _uuid(value):
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise ValueError("Use a valid UUID.") from None


def _now(value=None):
    value = value or datetime.now(timezone.utc)
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Use a timezone-aware time.")
    return value.astimezone(timezone.utc)


def _default(value):
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    return str(value)


def _json(value):
    return json.dumps(value, sort_keys=True, default=_default, ensure_ascii=False, separators=(",", ":"))


def _hash(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _record_hash(row):
    return _hash({k:v for k,v in row.items() if k not in _VOLATILE})


def _member(conn, org, member):
    row = conn.execute("SELECT m.is_owner,m.can_access_portfolio,u.email FROM user_orgs m "
                       "JOIN users u ON u.id=m.user_id WHERE m.org_id=%s AND m.user_id=%s FOR KEY SHARE OF m",
                       (org, member)).fetchone()
    if row is None or not (row["is_owner"] or row["can_access_portfolio"]):
        raise PermissionError("Portfolio access is required for portfolio reviews.")
    return row


def _lock(conn, org):
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("portfolio-review:" + org,))


def _period(start, end):
    try:
        start, end = date.fromisoformat(start), date.fromisoformat(end)
    except (ValueError, TypeError):
        raise ValueError("Use dates like 2026-11-06.") from None
    if end < start or (end-start).days > 31:
        raise ValueError("Choose a review period of at most 32 calendar days, with the end on or after the start.")
    return start, end


def _record(conn, org, kind, item_id):
    table = _TABLES[kind]  # fixed application names, never caller-controlled SQL
    return conn.execute(f"SELECT * FROM {table} WHERE org_id=%s AND id=%s", (org, item_id)).fetchone()


def _pin_states(conn, org, identities):
    """One query per source kind, scoped to the organization, without cross-request caching."""
    rows = {}
    for kind in ("message","meeting","task_source"):
        ids = sorted({key for k,key in identities if k==kind})
        if not ids:
            continue
        if kind == "message":
            sql = "SELECT id,source,author,body,occurred_at,source_url,source_state FROM inbox_messages WHERE org_id=%s AND id=ANY(%s::uuid[])"
        elif kind == "meeting":
            sql = ("SELECT id,source,external_id,title,occurred_at,attendees,project_id,status,transcript_text,owner_user_id,source_url "
                   "FROM meeting_records WHERE org_id=%s AND id=ANY(%s::uuid[])")
        else:
            sql = ("SELECT ts.id,ts.task_id,ts.source,ts.source_key,ts.label,ts.external_source,ts.external_id,"
                   "ts.inbox_message_id,ts.source_message_id,ts.url,ts.fields,ts.observed_values "
                   "FROM task_sources ts JOIN tasks t ON t.id=ts.task_id JOIN projects p ON p.id=t.project_id "
                   "WHERE p.org_id=%s AND ts.id=ANY(%s::uuid[])")
        rows.update({(kind,str(r["id"])):r for r in conn.execute(sql,(org,ids)).fetchall()})
    return rows


def _freeze_refs(conn, org, refs):
    """Persist identities and hashes, not source bodies or quotes. Keep transitive task sources."""
    if len(refs)>100 or not source_access.evidence_is_org_readable(conn,org,refs):
        return None
    clean = [{k:v for k,v in ref.items() if k in _REF_KEYS} for ref in refs]
    identities = set()
    for ref in clean:
        mid = source_access.message_ref(ref)
        if mid:
            identities.add(("message",_uuid(mid)))
        if ref.get("meeting_id"):
            identities.add(("meeting",_uuid(ref["meeting_id"])))
        if ref.get("task_source_id"):
            identities.add(("task_source",_uuid(ref["task_source_id"])))
    states = _pin_states(conn,org,identities)
    for kind,key in sorted(identities):
        row = states.get((kind,key))
        if row is None:
            return None
        if kind == "task_source":
            mid = row.get("source_message_id") or row.get("inbox_message_id")
            if mid:
                # A later reassociation must not release the old message's frozen interpretation.
                clean.append({"message_id":str(mid)})
                identities.add(("message",str(mid)))
    missing = identities-states.keys()
    states.update(_pin_states(conn,org,missing))
    if any(identity not in states for identity in identities):
        return None
    if not source_access.evidence_is_org_readable(conn,org,clean):
        return None
    # Version 1 hashes only the explicit source columns in _pin_states. Schema additions and
    # sync bookkeeping must not make a published review disappear after a later release.
    pins = [{"kind":kind,"id":key,"version":1,"hash":_hash(states[(kind,key)])} for kind,key in sorted(identities)]
    return {"refs":clean,"pins":pins}


def _freeze(conn, org, kind, record, data, refs, projects):
    pinned = _freeze_refs(conn,org,refs)
    latest = _record(conn,org,kind,str(record["id"]))
    if pinned is None or latest is None or _record_hash(record) != _record_hash(latest):
        return None
    return {**data,"item_type":kind,"item_id":str(record["id"]),"project_ids":projects,
            "_record_hash":_record_hash(record),"_evidence":pinned}


def _stream(conn, sql, params):
    with conn.cursor(name="review_"+uuid4().hex) as cursor:
        cursor.execute(sql,params)
        for row in cursor:
            yield row


def _capture(conn, org, member, start, end, now):
    from pmo_agents.portfolio_intelligence.attention_view import AttentionView
    from pmo_agents.portfolio_intelligence.evidence_chain import source_links

    projects = [dict(r) for r in conn.execute("SELECT id,project_name,status,target_completion_date FROM projects "
        "WHERE org_id=%s AND status<>'draft' ORDER BY project_name,id LIMIT %s", (org,MAX_PROJECTS)).fetchall()]
    view = AttentionView.for_member(conn,org,member)
    attention = []
    for candidate in view.shared_queue(MAX_ITEMS):
        kind, key = candidate["detail_type"], str(candidate["id"])
        row = _record(conn,org,kind,key)
        detail = view.item(kind,key)
        if row is None or detail is None:
            continue
        refs = [link.ref for link in source_links(conn,org,[(kind,key)])[(kind,key)]]
        data = {"headline":detail["headline"],"why":detail["why"],"severity":detail["severity"],
                "next_step":detail.get("action"),"change":detail.get("change"),
                "projects":[{"id":str(p["id"]),"name":p["name"]} for p in detail["projects"]]}
        item = _freeze(conn,org,kind,row,data,refs,[p["id"] for p in data["projects"]])
        if item:
            attention.append(item)
    decisions = []
    since = datetime.combine(start,time.min,timezone.utc)
    until = datetime.combine(end+timedelta(days=1),time.min,timezone.utc)
    with closing(_stream(conn,"SELECT * FROM decision_records WHERE org_id=%s AND status IN ('active','superseded') "
        "AND decided_at>=%s AND decided_at<%s ORDER BY decided_at DESC,id DESC", (org,since,until))) as rows:
        for row in rows:
            projects_for = [str(row["project_id"])] if row["project_id"] else []
            refs = [link.ref for link in source_links(conn,org,[("decision",str(row["id"]))])[("decision",str(row["id"]))]]
            item = _freeze(conn,org,"decision",row,{"text":row["decision_text"],"rationale":row["rationale"],
                "actor":row["actor"],"decided_at":row["decided_at"],"status":row["status"],
                "applied_change":row["applied_change"]},refs,projects_for)
            if item:
                decisions.append(item)
            if len(decisions)==MAX_ITEMS:
                break
    followups = []
    with closing(_stream(conn,"SELECT * FROM follow_up_reviews WHERE org_id=%s AND NOT is_personal "
        "AND status IN ('scheduled','due') AND coordination_state IN ('assigned','acknowledged','blocked') "
        "ORDER BY review_at NULLS LAST,id", (org,))) as rows:
        for row in rows:
            kind,key = row["entity_type"],str(row["entity_id"])
            if kind not in ("finding","proposal","decision") or view.item(kind,key) is None:
                continue
            refs = list(row["evidence_refs"] or []) + [link.ref for link in source_links(conn,org,[(kind,key)])[(kind,key)]]
            owner = conn.execute("SELECT u.email FROM users u JOIN user_orgs m ON m.user_id=u.id "
                                 "WHERE m.org_id=%s AND u.id=%s", (org,row["assigned_to_user_id"])).fetchone()
            project_ids = [str(p) for p in (row["context_project_ids"] or [])]
            if row["project_id"] and str(row["project_id"]) not in project_ids:
                project_ids.append(str(row["project_id"]))
            item = _freeze(conn,org,"follow_up",row,{"reason":row["reason"],"due_at":row["review_at"],
                "owner":owner["email"] if owner else "Unassigned","state":row["coordination_state"],
                "target_type":kind,"target_id":key},refs,project_ids)
            if item:
                followups.append(item)
            if len(followups)==MAX_ITEMS:
                break
    return json.loads(_json({"schema_version":1,"as_of":now,"projects":projects,
                            "attention":attention,"decisions":decisions,"followups":followups}))


def _load(conn,org,member,review_id):
    row = conn.execute("SELECT * FROM portfolio_review_revisions WHERE org_id=%s AND id=%s "
                       "AND (published_at IS NOT NULL OR prepared_by=%s)", (org,_uuid(review_id),member)).fetchone()
    if row is None:
        raise ValueError("Review is unavailable.")
    return row


def _check_entries(conn,org,member,entries,*,shared=False):
    """Batch every current-access check; published history may differ from current record content."""
    if not entries:
        return [],{}
    identities = {(e["item_type"],e["item_id"]) for e in entries}
    identities.update((e["target_type"],e["target_id"]) for e in entries if e["item_type"]=="follow_up")
    records = {}
    for kind,table in _TABLES.items():
        ids = sorted({key for k,key in identities if k==kind})
        if ids:
            records.update({(kind,str(r["id"])):r for r in conn.execute(
                f"SELECT * FROM {table} WHERE org_id=%s AND id=ANY(%s::uuid[])",(org,ids)).fetchall()})
    projects = sorted({p for e in entries for p in e["project_ids"]})
    present = {str(r["id"]) for r in conn.execute("SELECT id FROM projects WHERE org_id=%s AND id=ANY(%s::uuid[])",
                                                (org,projects)).fetchall()} if projects else set()
    audiences = source_access.audiences(conn,org,{i:e["_evidence"]["refs"] for i,e in enumerate(entries)})
    states = _pin_states(conn,org,{(p["kind"],p["id"]) for e in entries for p in e["_evidence"]["pins"]})
    allowed = []
    for i,e in enumerate(entries):
        readable = audiences[i] is source_access.EVERYONE if shared else source_access.can_see(audiences[i],member)
        readable = readable and (e["item_type"],e["item_id"]) in records and set(e["project_ids"])<=present
        if e["item_type"]=="follow_up":
            readable = readable and (e["target_type"],e["target_id"]) in records
        for pin in e["_evidence"]["pins"]:
            state = states.get((pin["kind"],pin["id"]))
            readable = readable and pin.get("version",1)==1 and state is not None and _hash(state)==pin["hash"]
        allowed.append(bool(readable))
    return allowed,records


def _metadata(row):
    from pmo_agents.pilot_scope import paused
    result = {k:row[k] for k in ("id","series_id","revision","title","period_start","period_end",
                                "prepared_at","prepared_by_label","published_at","snapshot_hash")}
    result.update(status="published" if row["published_at"] else "draft",
        organization_id=str(row["org_id"]),
        exports_enabled=not paused("exports"),
        web_path=f"/orgs/{row['org_id']}/portfolio/reviews/{row['id']}",
        latest_path=f"/orgs/{row['org_id']}/portfolio/reviews/series/{row['series_id']}")
    return json.loads(_json(result))


def get(conn, org_id, member_id, review_id):
    _member(conn,org_id,member_id)
    row = _load(conn,org_id,member_id,review_id)
    saved = row["snapshot"]
    data = {"as_of":saved["as_of"]}
    current_ids = {str(r["id"]) for r in conn.execute("SELECT id FROM projects WHERE org_id=%s AND id=ANY(%s::uuid[])",
        (org_id,[p["id"] for p in saved["projects"]])).fetchall()}
    data["projects"] = [p for p in saved["projects"] if p["id"] in current_ids]
    entries = [e for section in ("attention","decisions","followups") for e in saved[section]]
    allowed,_ = _check_entries(conn,org_id,member_id,entries)
    permitted = iter(allowed)
    for section in ("attention","decisions","followups"):
        data[section] = [{k:v for k,v in e.items() if not k.startswith("_")} for e in saved[section] if next(permitted)]
    return {**_metadata(row),"snapshot":data,"notice":NOTICE}


def list_reviews(conn, org_id, member_id, before_id=""):
    _member(conn,org_id,member_id)
    params = [org_id,member_id]
    where = ""
    if before_id:
        before = _load(conn,org_id,member_id,before_id)
        where = " AND (prepared_at,id)<(%s,%s)"
        params += [before["prepared_at"],before["id"]]
    rows = conn.execute(f"SELECT {_METADATA_COLUMNS} FROM portfolio_review_revisions WHERE org_id=%s "
                        "AND (published_at IS NOT NULL OR prepared_by=%s)" + where +
                        " ORDER BY prepared_at DESC,id DESC LIMIT 21", params).fetchall()
    return {"reviews":[_metadata(r) for r in rows[:20]],"next_before_id":str(rows[19]["id"]) if len(rows)>20 else None}


def latest(conn, org_id, member_id, series_id):
    _member(conn,org_id,member_id)
    row = conn.execute("SELECT id FROM portfolio_review_revisions WHERE org_id=%s AND series_id=%s "
                       "AND published_at IS NOT NULL ORDER BY revision DESC LIMIT 1", (org_id,_uuid(series_id))).fetchone()
    if row is None:
        raise ValueError("Published review is unavailable.")
    return get(conn,org_id,member_id,str(row["id"]))


def prepare(conn, org_id, member_id, request_id, period_start, period_end, title="Portfolio review", *, now=None):
    request_id,now = _uuid(request_id),_now(now)
    start,end = _period(period_start,period_end)
    if not isinstance(title,str) or not title.strip() or len(title)>180:
        raise ValueError("Use a title of 1–180 characters.")
    title = title.strip()
    with conn.transaction():
        _lock(conn,org_id)
        actor = _member(conn,org_id,member_id)
        prior = conn.execute("SELECT * FROM portfolio_review_revisions WHERE org_id=%s AND prepared_by=%s "
                             "AND prepare_request_id=%s", (org_id,member_id,request_id)).fetchone()
        if prior:
            if (prior["period_start"],prior["period_end"],prior["title"]) != (start,end,title):
                raise ValueError("This request was already used for a different review.")
            return get(conn,org_id,member_id,str(prior["id"]))
        conn.execute("INSERT INTO portfolio_review_series(org_id,period_start,period_end) VALUES (%s,%s,%s) "
                     "ON CONFLICT DO NOTHING", (org_id,start,end))
        series = conn.execute("SELECT id FROM portfolio_review_series WHERE org_id=%s AND period_start=%s AND period_end=%s",
                              (org_id,start,end)).fetchone()["id"]
        revision = conn.execute("SELECT coalesce(max(revision),0)+1 AS n FROM portfolio_review_revisions WHERE series_id=%s",
                                (series,)).fetchone()["n"]
        snapshot = _capture(conn,org_id,member_id,start,end,now)
        row = conn.execute("""INSERT INTO portfolio_review_revisions(org_id,series_id,period_start,period_end,revision,title,
            prepared_by,prepared_by_label,prepare_request_id,prepared_at,snapshot,snapshot_hash)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s) RETURNING id""",
            (org_id,series,start,end,revision,title,member_id,actor["email"],request_id,now,_json(snapshot),_hash(snapshot))).fetchone()
        return get(conn,org_id,member_id,str(row["id"]))


def publish(conn, org_id, member_id, review_id, snapshot_hash, request_id, *, confirmed=False, now=None):
    request_id,now = _uuid(request_id),_now(now)
    if confirmed is not True:
        raise ValueError("Review this exact draft and confirm publication first.")
    with conn.transaction():
        _lock(conn,org_id)
        _member(conn,org_id,member_id)
        row = _load(conn,org_id,member_id,review_id)
        if str(row["prepared_by"]) != str(member_id):
            raise PermissionError("Only the preparer may publish this draft. Prepare your own revision.")
        if snapshot_hash != row["snapshot_hash"] or _hash(row["snapshot"]) != snapshot_hash:
            raise ValueError("The draft identity does not match. Open the saved draft before publishing.")
        if row["published_at"] is not None:
            if str(row["publish_request_id"]) != request_id:
                raise ValueError("This revision is already published. Open its saved link.")
            return get(conn,org_id,member_id,str(row["id"]))
        if now < row["prepared_at"]:
            raise ValueError("Publication cannot precede preparation.")
        newer = conn.execute("SELECT 1 FROM portfolio_review_revisions WHERE series_id=%s AND revision>%s "
                             "AND published_at IS NOT NULL", (row["series_id"],row["revision"])).fetchone()
        if newer:
            raise ValueError("A newer revision is already published. Prepare a replacement revision.")
        saved = row["snapshot"]
        current = [dict(p) for p in conn.execute("SELECT id,project_name,status,target_completion_date FROM projects "
            "WHERE org_id=%s AND id=ANY(%s::uuid[]) ORDER BY project_name,id", (org_id,[p["id"] for p in saved["projects"]])).fetchall()]
        if json.loads(_json(current)) != saved["projects"]:
            raise ValueError("Project state changed after preparation. Prepare a new draft.")
        entries = [e for section in ("attention","decisions","followups") for e in saved[section]]
        allowed,records = _check_entries(conn,org_id,member_id,entries,shared=True)
        if not all(allowed):
            raise ValueError("Draft evidence changed or is unavailable. Prepare a new draft.")
        for entry in entries:
            record = records[(entry["item_type"],entry["item_id"])]
            if _record_hash(record) != entry["_record_hash"]:
                raise ValueError("A reviewed item changed after preparation. Prepare a new draft.")
        conn.execute("UPDATE portfolio_review_revisions SET published_at=%s,published_by=%s,publish_request_id=%s "
                     "WHERE org_id=%s AND id=%s", (now,member_id,request_id,org_id,review_id))
        return get(conn,org_id,member_id,review_id)


def as_text(review):
    """Pinned, current-access-filtered export. No fresh summaries or inference."""
    s = review["snapshot"]
    lines = [review["title"],f"Review {review['id']} · Revision {review['revision']} · {review['status']}",
             f"Period {review['period_start']} to {review['period_end']} · Prepared {review['prepared_at']}",
             f"Prepared by {review['prepared_by_label']}",f"Published {review['published_at'] or 'Not published'}",review["notice"],"",
             "PROJECTS AT PREPARATION"]
    lines += [f"{p['project_name']} · Target {p['target_completion_date'] or 'Not set'}" for p in s["projects"]]
    lines += ["","ATTENTION AT PREPARATION"]
    for item in s["attention"]:
        lines += [item["headline"],item["why"] or "",item["next_step"] or ""]
        if item["change"]:
            c = item["change"]
            lines += [f"Proposed {c['field']}: {c['current']} -> {c['proposed']}. Requires separate approval."]
    lines += ["","RECORDED DECISIONS IN THE PERIOD"]
    for item in s["decisions"]:
        lines += [f"{item['text']} · {item['actor'] or 'Actor not recorded'} · {item['decided_at']}",item["rationale"] or ""]
        if item["applied_change"]:
            c = item["applied_change"]
            lines += [f"Recorded {c.get('field','change').replace('_',' ')}: {c.get('previous_value')} -> {c.get('value')}."]
    lines += ["","SHARED FOLLOW-THROUGH AT PREPARATION"]
    lines += [f"{i['reason']} · Owner at review {i['owner']} · Due {i['due_at']} · {i['state']}" for i in s["followups"]]
    return "\n".join(lines)+"\n"
