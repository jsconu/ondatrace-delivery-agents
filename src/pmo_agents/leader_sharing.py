"""Which takeaways from a project manager's own sources reach the organization's leaders (pilot spec,
docs/pilot-spec.md, "What reaches the leader" and "Sensitive content").

Leaders see takeaways, never quotes: an item resting on a shared source becomes visible to them, while
the source's text, sender and quotes stay its owner's (source_access.audiences, takeaway audience;
the item page strips text for anyone who can't read the source itself).

A personal source's takeaways reach the leaders when nothing narrows its own audience (a revoked or
edited source, or one whose owner left, is never widened) and:
- the project manager chose to share it, or
- the automatic rule holds: the source is matched to a project (a confirmed evidence link, or a
  meeting attributed to the project), a project team member other than its owner took part, and the
  owner's choice for that kind of source is "share automatically". For an org tool connected with a
  chosen scope (a Teams channel, a Smartsheet sheet, Kantata workspaces), being matched is enough.
A source the project manager chose to keep never reaches them. Anything else waits as a suggestion for
the project manager to share or keep.

Sensitive content (health, compensation, performance reviews, personal life) never becomes a leader
takeaway: `sensitive` screens the text an item would show them. It's a fixed list, tested against
tests/data/sensitive_examples.json, and it supplements the access rules rather than replacing them.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

AUTO, ASK = "auto", "ask"
KINDS = ("email", "meetings")

# Org tools whose connection names a scope (the chosen channel, sheet, workspaces or Salesforce
# customer accounts): matched messages from them are project material.
_SCOPED_TOOLS = {"teams_signal": "channel_id", "smartsheet_signal": "sheet_id", "kantata_signal": "workspace_ids",
                 "salesforce_signal": "account_ids"}

_EMAIL = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")

# Health, compensation, performance and personal life. Phrases, not single loose words, where a
# word alone is common in project talk ("review", "leave", "raise").
_SENSITIVE = {
    "health": r"\b(medical|diagnos\w*|surgery|illness|sick (leave|day)|hospital\w*|therapy|therapist|"
              r"mental health|pregnan\w*|maternity|paternity|disability|doctor'?s? (note|appointment)|"
              r"chemo\w*|cancer|injur(y|ed))\b",
    "compensation": r"\b(salary|salaries|compensation|pay (rise|raise|cut|band|grade)|bonus(es)?|"
                    r"stock options|equity grant|severance|payroll for)\b",
    "performance": r"\b(performance (review|improvement plan|issue|concern|rating)|\bPIP\b|"
                   r"disciplinary|written warning|being (fired|let go|terminated)|termination of|"
                   r"underperform\w*|poor performance)\b",
    "personal": r"\b(divorce|bereavement|funeral|family emergency|personal (matter|reasons|issue)|"
                r"relationship (problems|issues)|immigration status|visa (issue|problem)|"
                r"religio\w*|sexual orientation)\b",
}
_SENSITIVE_RE = {k: re.compile(v, re.IGNORECASE) for k, v in _SENSITIVE.items()}


def sensitive(text: str | None) -> str | None:
    """The sensitive category `text` falls in, or None."""
    for category, pattern in _SENSITIVE_RE.items():
        if text and pattern.search(text):
            return category
    return None


def leaders(conn, org_id: str) -> frozenset[str]:
    """The organization's designated leaders: members who said they lead several projects."""
    return frozenset(str(r["user_id"]) for r in conn.execute(
        "SELECT user_id FROM user_orgs WHERE org_id = %s AND work_role = 'leader'", (org_id,)).fetchall())


def preference(conn, org_id: str, user_id: str, kind: str) -> str:
    if kind not in KINDS:
        raise ValueError(kind)
    row = conn.execute(f"SELECT share_{kind} AS v FROM user_orgs WHERE org_id = %s AND user_id = %s",
                       (org_id, user_id)).fetchone()
    return row["v"] if row else ASK


def set_preference(conn, org_id: str, user_id: str, kind: str, value: str) -> None:
    if kind not in KINDS or value not in (AUTO, ASK):
        raise ValueError("Choose to share automatically or to be asked first.")
    conn.execute(f"UPDATE user_orgs SET share_{kind} = %s WHERE org_id = %s AND user_id = %s",
                 (value, org_id, user_id))


def decide(conn, org_id: str, user_id: str, *, message_ids: Iterable[str] = (), meeting_ids: Iterable[str] = (),
           share: bool) -> int:
    """The owner's explicit choice for their own sources: share their takeaways with leaders, or keep
    them. Only sources `user_id` owns are affected; returns how many."""
    decision = "shared" if share else "kept"
    owned_messages = [str(r["id"]) for r in conn.execute(
        "SELECT id FROM inbox_messages WHERE org_id = %s AND id = ANY(%s::uuid[]) AND is_personal AND owner_user_id = %s",
        (org_id, list(message_ids), user_id)).fetchall()] if message_ids else []
    owned_meetings = [str(r["id"]) for r in conn.execute(
        "SELECT id FROM meeting_records WHERE org_id = %s AND id = ANY(%s::uuid[]) AND owner_user_id = %s",
        (org_id, list(meeting_ids), user_id)).fetchall()] if meeting_ids else []
    for source_type, ids in (("message", owned_messages), ("meeting", owned_meetings)):
        for source_id in ids:
            conn.execute(
                "INSERT INTO source_share_decisions (org_id, source_type, source_id, decision, decided_by) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (org_id, source_type, source_id) DO UPDATE SET "
                "decision = EXCLUDED.decision, decided_by = EXCLUDED.decided_by, decided_at = now()",
                (org_id, source_type, source_id, decision, user_id))
    return len(owned_messages) + len(owned_meetings)


def _decisions(conn, org_id: str, source_type: str, ids: list[str]) -> dict[str, str]:
    if not ids:
        return {}
    return {str(r["source_id"]): r["decision"] for r in conn.execute(
        "SELECT source_id, decision FROM source_share_decisions WHERE org_id = %s AND source_type = %s "
        "AND source_id = ANY(%s::uuid[])", (org_id, source_type, ids)).fetchall()}


def _teams(conn, org_id: str, project_ids: set[str]) -> dict[str, set[str]]:
    """Each project's team, as lower-case emails: its members in Ondatrace and its stakeholders."""
    if not project_ids:
        return {}
    teams: dict[str, set[str]] = {p: set() for p in project_ids}
    for r in conn.execute(
            "SELECT m.project_id, u.email FROM project_members m JOIN users u ON u.id = m.user_id "
            "JOIN projects p ON p.id = m.project_id WHERE p.org_id = %s AND m.project_id = ANY(%s::uuid[])",
            (org_id, sorted(project_ids))).fetchall():
        teams[str(r["project_id"])].add(r["email"].strip().lower())
    for r in conn.execute(
            "SELECT s.project_id, s.contact_info FROM project_stakeholders s JOIN projects p ON p.id = s.project_id "
            "WHERE p.org_id = %s AND s.project_id = ANY(%s::uuid[])", (org_id, sorted(project_ids))).fetchall():
        for value in (r["contact_info"] or {}).values():
            if isinstance(value, str):
                teams[str(r["project_id"])] |= {e.lower() for e in _EMAIL.findall(value)}
    return teams


def _owner_emails(conn, user_ids: set[str]) -> dict[str, str]:
    if not user_ids:
        return {}
    return {str(r["id"]): r["email"].strip().lower() for r in conn.execute(
        "SELECT id, email FROM users WHERE id = ANY(%s::uuid[])", (sorted(user_ids),)).fetchall()}


def _preferences(conn, org_id: str, user_ids: set[str]) -> dict[str, dict[str, str]]:
    if not user_ids:
        return {}
    return {str(r["user_id"]): {"email": r["share_email"], "meetings": r["share_meetings"]} for r in conn.execute(
        "SELECT user_id, share_email, share_meetings FROM user_orgs WHERE org_id = %s AND user_id = ANY(%s::uuid[])",
        (org_id, sorted(user_ids))).fetchall()}


def _message_kind(source: str) -> str | None:
    if source.endswith("_email"):
        return "email"
    if source.endswith("_calendar"):
        return "meetings"
    return None


def shared_messages(conn, org_id: str, message_ids: list[str]) -> set[str]:
    """Among these personal messages, the ones whose takeaways reach the leaders."""
    if not message_ids:
        return set()
    rows = conn.execute(
        "SELECT m.id, m.source, m.author, m.participants, m.owner_user_id, m.external_source, "
        "CASE WHEN m.external_source = 'host_evidence' THEN m.body END AS host_observation, "
        "ARRAY(SELECT l.project_id::text FROM project_evidence_links l JOIN projects p ON p.id = l.project_id "
        "      WHERE l.inbox_message_id = m.id AND p.org_id = m.org_id) AS projects "
        "FROM inbox_messages m WHERE m.org_id = %s AND m.id = ANY(%s::uuid[]) AND m.is_personal "
        "AND m.source_state = 'current' AND m.access_mode = 'org'",
        (org_id, message_ids)).fetchall()
    decided = _decisions(conn, org_id, "message", [str(r["id"]) for r in rows])
    owners = {str(r["owner_user_id"]) for r in rows if r["owner_user_id"]}
    prefs, owner_email = _preferences(conn, org_id, owners), _owner_emails(conn, owners)
    teams = _teams(conn, org_id, {p for r in rows for p in r["projects"]})
    scoped = {str(r["id"]): r for r in conn.execute(
        "SELECT id, connector_type, config FROM org_connectors WHERE org_id = %s AND id::text = ANY(%s)",
        (org_id, [r["external_source"] for r in rows if r["source"] in _SCOPED_TOOLS])).fetchall()}
    out = set()
    for r in rows:
        mid, owner = str(r["id"]), str(r["owner_user_id"] or "")
        if sensitive(r["host_observation"]):
            continue
        if mid in decided:
            if decided[mid] == "shared":
                out.add(mid)
            continue
        if not r["projects"] or not owner:
            continue  # not matched to a project: stays the owner's
        if r["source"] in _SCOPED_TOOLS:
            connector = scoped.get(str(r["external_source"]))
            if connector and (connector["config"] or {}).get(_SCOPED_TOOLS[r["source"]]):
                out.add(mid)
            continue
        kind = _message_kind(r["source"])
        if kind is None or prefs.get(owner, {}).get(kind) != AUTO:
            continue
        # Whoever sent it or received it, other than its owner.
        people = " ".join([r["author"] or ""] + list(r["participants"] or []))
        authors = {e.lower() for e in _EMAIL.findall(people)} - {owner_email.get(owner)}
        if any(authors & teams.get(p, set()) for p in r["projects"]):
            out.add(mid)
    return out


def shared_meetings(conn, org_id: str, meeting_ids: list[str]) -> set[str]:
    """Among these meetings, the owned ones whose takeaways reach the leaders."""
    if not meeting_ids:
        return set()
    rows = conn.execute(
        "SELECT id, owner_user_id, project_id, attendees FROM meeting_records "
        "WHERE org_id = %s AND id = ANY(%s::uuid[]) AND owner_user_id IS NOT NULL", (org_id, meeting_ids)).fetchall()
    decided = _decisions(conn, org_id, "meeting", [str(r["id"]) for r in rows])
    owners = {str(r["owner_user_id"]) for r in rows}
    prefs, owner_email = _preferences(conn, org_id, owners), _owner_emails(conn, owners)
    teams = _teams(conn, org_id, {str(r["project_id"]) for r in rows if r["project_id"]})
    out = set()
    for r in rows:
        mid, owner = str(r["id"]), str(r["owner_user_id"])
        if mid in decided:
            if decided[mid] == "shared":
                out.add(mid)
            continue
        if not r["project_id"] or prefs.get(owner, {}).get("meetings") != AUTO:
            continue
        attendees = {str(a.get("email") or "").strip().lower() for a in (r["attendees"] or []) if isinstance(a, dict)}
        if (attendees - {"", owner_email.get(owner)}) & teams.get(str(r["project_id"]), set()):
            out.add(mid)
    return out


_WORD = re.compile(r"[a-z0-9']+")


def repeats_source(text: str | None, excerpts: Iterable[str], run: int = 6) -> bool:
    """Whether `text` repeats `run` or more consecutive words of any excerpt: a takeaway that's really
    the quote, which a leader mustn't see (pilot spec: takeaways, never quotes)."""
    words = _WORD.findall((text or "").lower())
    if not words:
        return False
    grams = {tuple(words[i:i + run]) for i in range(len(words) - run + 1)}
    for excerpt in excerpts:
        quoted = _WORD.findall((excerpt or "").lower())
        if quoted == words or any(tuple(quoted[i:i + run]) in grams for i in range(len(quoted) - run + 1)):
            return True
    return False


def plain_takeaway(item: dict) -> str:
    """What a leader sees instead of wording that repeats the source: what kind of change, where."""
    kind = str(item.get("kind") or "change").replace("_", " ")
    projects = ", ".join(p.get("name") for p in item.get("projects") or [] if p.get("name"))
    severity = f"{item['severity']} " if item.get("severity") else ""
    return f"A {severity}{kind}{' on ' + projects if projects else ''}, raised in the project manager's meetings or email"
