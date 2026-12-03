"""Setting up a pilot organization (docs/implementation/pilot-scope.md).

On a person's first visit to a pilot organization (orgs.is_pilot) they say what they do there: a PMO /
multi-project leader, a project manager, or (Owners and Admins only) an account admin who does
neither (user_orgs.work_role). That decides what Today leads with
(project_members.resolve_today_scope). A project manager also ticks the projects they manage. The
Owner -- the organization's account admin -- then picks any number of supported sources for the pilot
(orgs.pilot_sources); meeting transcripts are included separately. Connecting any unchosen
source is refused while the pilot lasts. Last, the Owner names the pilot's outcome: what the
organization is trying to achieve, who is accountable, and a few commitments that matter
(orgs.pilot_outcome). coverage() shows what Ondatrace can and can't see. Organizations that aren't
pilots are unaffected.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

WORK_ROLES = {
    "leader": "PMO or portfolio leader — I oversee several projects",
    "project_manager": "Project manager — I run my own projects",
}
# What someone does, not what they may do: Owner and Admin come only from registering the organization or from an
# Owner's promotion on the Members page, never from this answer. An Owner or Admin who also runs or oversees projects
# picks leader or project manager like anyone else; one who does neither picks this, offered only to them.
ADMIN_ROLE = "admin"
ADMIN_ROLE_LABEL = "Neither — I only manage the account for my team"


# The short names shown wherever a role is listed (Members, pilot usage, reports). Every role, in display order.
ROLE_NAMES = {"leader": "Leader", "project_manager": "Project manager", ADMIN_ROLE: "Only manages the account"}


def manages_account(membership) -> bool:
    """An Owner or Admin: the only people who may say managing the account is all they do."""
    return bool(membership and (membership.get("is_owner") or membership.get("is_admin")))


def role_options(membership) -> dict[str, str]:
    """The answers this Org Membership may give; the account-only answer comes last, for an Owner or Admin."""
    return WORK_ROLES | ({ADMIN_ROLE: ADMIN_ROLE_LABEL} if manages_account(membership) else {})


def refusal(role: str) -> str:
    """Why an answer isn't available to this person."""
    if role == ADMIN_ROLE:
        return "Only an Owner or Admin can only manage the account. Choose leader or project manager."
    return "Choose leader or project manager."


def _membership(conn, org_id: str, user_id: str):
    return conn.execute("SELECT is_owner, is_admin FROM user_orgs WHERE org_id = %s AND user_id = %s",
                        (org_id, user_id)).fetchone()


def account_access_changed(conn, org_id: str, user_id: str) -> None:
    """Called after someone stops (or starts) being an Owner or Admin. Someone who only managed the account and no
    longer manages it has no answer left: they are asked again on their next visit."""
    if work_role(conn, org_id, user_id) == ADMIN_ROLE and not manages_account(_membership(conn, org_id, user_id)):
        conn.execute("UPDATE user_orgs SET work_role = NULL WHERE org_id = %s AND user_id = %s", (org_id, user_id))

_ORG = r"/orgs/[^/]+"


@dataclass(frozen=True)
class Source:
    label: str
    note: str
    # Where connecting it starts: full-path regular expressions. Callbacks and disconnects stay open.
    connect_paths: tuple[str, ...]
    # Whether each person connects their own account (True) or it's connected once for the organization.
    personal: bool = False
    # The stored connection and connector types this source reads through. Reads obey the choice by
    # these, not by URL, since an account may have been connected before setup.
    reads: tuple[str, ...] = ()


SOURCES: dict[str, Source] = {
    "slack": Source("Slack", "Channels your team works in", (
        _ORG + r"/connectors/slack/connect-signal", _ORG + r"/projects/[^/]+/connectors/slack/connect"),
        reads=("slack_comms", "slack_signal")),
    "jira": Source("Jira", "Issues, dates and owners", (
        _ORG + r"/sources/jira/connect(-mine)?", _ORG + r"/projects/[^/]+/connectors/jira/connect"),
        reads=("jira_cloud_ppm", "jira_cloud_site")),
    "microsoft_365": Source("Microsoft 365", "Each person's Outlook mail, calendar and Word documents", (
        r"/account/connect/microsoft", r"/(email|calendar|docs)/connect/microsoft"), personal=True,
        reads=("microsoft_email", "microsoft_calendar")),
    "google_workspace": Source("Google Workspace", "Each person's Google Calendar and Docs (not Gmail)", (
        r"/account/connect/google", r"/(calendar|docs)/connect/google"), personal=True,
        reads=("google_email", "google_calendar")),
    "teams": Source("Microsoft Teams channels", "Channel conversations", (_ORG + r"/sources/teams/(connect|oauth)",),
                    personal=True, reads=("teams_signal",)),
    "salesforce": Source("Salesforce", "Deals and commitments to customers", (
        _ORG + r"/sources/salesforce/(connect|oauth)",), personal=True, reads=("salesforce_signal",)),
    "smartsheet": Source("Smartsheet", "Plans and schedules", (_ORG + r"/sources/smartsheet/connect",), personal=True,
                         reads=("smartsheet_signal",)),
    "kantata": Source("Kantata", "Projects, resourcing and time", (_ORG + r"/sources/kantata/connect",), personal=True,
                      reads=("kantata_signal",)),
}

# Connector types that aren't a pilot source: development fakes and the generic MCP bridge. Every
# other stored type must belong to exactly one source above (tests/test_pilot_scope.py checks this).
NOT_A_SOURCE = frozenset({"fake_ppm", "fake_comms", "mcp_ppm", "mcp_comms"})


def personal_type(provider: str, kind: str) -> str:
    """The stored type of a person's own connection: e.g. ("google", "email") -> "google_email"."""
    return f"{provider}_{kind}"

_CONNECT = {key: tuple(re.compile(p) for p in s.connect_paths) for key, s in SOURCES.items()}

# Stored connector/provider types, rather than URLs: reads must obey the same choice even when
# the account was connected before setup, or a worker scope was queued before the choice changed.
_READ_SOURCES = {t: key for key, source in SOURCES.items() for t in source.reads}


def read_allowed(conn, org_id: str, source_type: str) -> bool:
    """Whether a new provider read is allowed. Existing evidence and review history stay intact.
    Meeting transcripts use their own entry point and are always included in the pilot."""
    from pmo_agents.config import settings
    from pmo_agents.pilot_scope import paused
    if source_type == "google_email" and paused("gmail"):
        return False
    if not settings.pilot_setup:
        return True
    chosen = chosen_sources(conn, org_id)
    return chosen is None or _READ_SOURCES.get(source_type) in chosen


def skipped_read() -> dict:
    return {"status": "pilot_source_paused", "synced": False, "sync_complete": False}


def source_for_path(path: str) -> str | None:
    """The source a request starts connecting, if it does."""
    return next((key for key, patterns in _CONNECT.items() if any(p.fullmatch(path) for p in patterns)), None)


# --- roles ----------------------------------------------------------------------------------------

def work_role(conn, org_id: str, user_id: str) -> str | None:
    row = conn.execute("SELECT work_role FROM user_orgs WHERE org_id = %s AND user_id = %s", (org_id, user_id)).fetchone()
    return row["work_role"] if row else None


def set_work_role(conn, org_id: str, user_id: str, role: str, managed_project_ids: list[str] = (),
                  *, may_lead: bool = False) -> str:
    """Records what the person does here and returns the role they now have. A project manager is
    made manager of the projects they ticked (project_members); their earlier assignments stay.
    Callers pass projects only for someone who already sees the whole portfolio: for anyone else,
    project membership is what they may see.

    Leaders receive takeaways from project managers' own email and meetings, so only the Owner
    designates them (`may_lead` is true for the Owner, see set_leader). Anyone else choosing leader
    is recorded as asking and works as a project manager until the Owner confirms. A leader keeps the
    role when saving it again. Only an Owner or Admin may answer that they only manage the account; that is checked
    here against their membership, so no caller can grant it."""
    from pmo_agents.project_members import set_project_member
    if role == ADMIN_ROLE:
        # Account admin: no projects to pick and no leader access. Only an Owner or Admin may say it.
        if not manages_account(_membership(conn, org_id, user_id)):
            raise ValueError(refusal(role))
        conn.execute("UPDATE user_orgs SET work_role = %s, leader_requested_at = NULL WHERE org_id = %s AND user_id = %s",
                     (role, org_id, user_id))
        return role
    if role not in WORK_ROLES:
        raise ValueError(refusal(role))
    if role == "leader" and not may_lead and work_role(conn, org_id, user_id) != "leader":
        role = "project_manager"
        conn.execute("UPDATE user_orgs SET work_role = %s, leader_requested_at = COALESCE(leader_requested_at, now()) "
                     "WHERE org_id = %s AND user_id = %s", (role, org_id, user_id))
    else:
        conn.execute("UPDATE user_orgs SET work_role = %s, leader_requested_at = NULL WHERE org_id = %s AND user_id = %s",
                     (role, org_id, user_id))
    if role == "project_manager":
        for project_id in managed_project_ids:
            set_project_member(conn, org_id, project_id, user_id, "manager", added_by=user_id)
    return role


def leader_requested(conn, org_id: str, user_id: str) -> bool:
    row = conn.execute("SELECT leader_requested_at FROM user_orgs WHERE org_id = %s AND user_id = %s",
                       (org_id, user_id)).fetchone()
    return bool(row and row["leader_requested_at"])


def leader_requests(conn, org_id: str) -> list[dict]:
    """People waiting for the Owner to confirm them as a leader."""
    return [dict(r) for r in conn.execute(
        "SELECT u.id AS user_id, u.email FROM user_orgs uo JOIN users u ON u.id = uo.user_id "
        "WHERE uo.org_id = %s AND uo.leader_requested_at IS NOT NULL ORDER BY uo.leader_requested_at", (org_id,)).fetchall()]


def set_leader(conn, org_id: str, user_id: str, lead: bool) -> bool:
    """The Owner makes someone a leader, or a project manager. Clears any request. Returns whether
    the role changed."""
    before = work_role(conn, org_id, user_id)
    after = set_work_role(conn, org_id, user_id, "leader" if lead else "project_manager", may_lead=True)
    return before != after

# --- sources --------------------------------------------------------------------------------------

def chosen_sources(conn, org_id: str) -> list[str] | None:
    """The organization's pilot sources, or None when it isn't a pilot or hasn't chosen yet."""
    row = conn.execute("SELECT is_pilot, pilot_sources FROM orgs WHERE id = %s", (org_id,)).fetchone()
    return list(row["pilot_sources"]) if row and row["is_pilot"] and row["pilot_sources"] is not None else None


def set_sources(conn, org_id: str, keys: list[str]) -> None:
    keys = list(dict.fromkeys(keys))
    if not keys:
        raise ValueError("Choose at least one source.")
    if unknown := [k for k in keys if k not in SOURCES]:
        raise ValueError(f"Unknown source {unknown[0]!r}.")
    conn.execute("UPDATE orgs SET pilot_sources = %s WHERE id = %s", (keys, org_id))


def blocked_source(conn, path: str, user_id: str | None) -> Source | None:
    """The source a request would connect, when the pilot it belongs to didn't choose it. An org's own
    connect pages follow that org's choice; a person's account sign-ins (no org in the address) are
    allowed when any pilot organization they belong to chose that source, or none has chosen yet."""
    from pmo_agents.config import settings
    key = source_for_path(path)
    if key is None or not settings.pilot_setup:
        return None
    match = re.match(_ORG, path)
    if match:
        org_ids = [match.group(0).split("/")[2]]
    elif user_id:
        org_ids = [str(r["org_id"]) for r in conn.execute(
            "SELECT uo.org_id FROM user_orgs uo JOIN orgs o ON o.id = uo.org_id WHERE uo.user_id = %s AND o.is_pilot",
            (user_id,)).fetchall()]
    else:
        return None
    choices = [c for c in (chosen_sources(conn, org_id) for org_id in org_ids) if c is not None]
    if not choices or any(key in c for c in choices):
        return None
    return SOURCES[key]


# --- the setup steps ------------------------------------------------------------------------------

SETUP_PATH = "/orgs/{org_id}/pilot-setup"


def setup_step(conn, org_id: str, user_id: str, *, is_owner: bool) -> str | None:
    """What this person still has to do before using a pilot organization: "role", then for the Owner
    "sources", "meetings" and "outcome"; or None."""
    from pmo_agents.config import settings
    if not settings.pilot_setup:
        return None
    org = conn.execute("SELECT is_pilot, pilot_sources, pilot_meeting_tools, pilot_outcome FROM orgs WHERE id = %s",
                       (org_id,)).fetchone()
    if not org or not org["is_pilot"]:
        return None
    if work_role(conn, org_id, user_id) is None:
        return "role"
    if is_owner and org["pilot_sources"] is None:
        return "sources"
    if is_owner and org["pilot_meeting_tools"] is None:
        return "meetings"
    if is_owner and org["pilot_outcome"] is None:
        return "outcome"
    return None


# --- meetings -------------------------------------------------------------------------------------

# Where a pilot organization meets. Transcripts come in automatically from each (Teams through the
# Microsoft transcript sign-in, the rest through pmo_agents/meeting_platforms).
MEETING_TOOLS = {"teams": "Microsoft Teams", "zoom": "Zoom", "webex": "Webex", "google_meet": "Google Meet"}


def meeting_tools(conn, org_id: str) -> list[str] | None:
    row = conn.execute("SELECT pilot_meeting_tools FROM orgs WHERE id = %s", (org_id,)).fetchone()
    return list(row["pilot_meeting_tools"]) if row and row["pilot_meeting_tools"] is not None else None


def set_meeting_tools(conn, org_id: str, keys: list[str], *, participants_told: bool) -> None:
    """Records where the organization meets and turns meeting transcripts on. A transcript holds
    everyone's words, so the Owner confirms the people in those meetings know they're read."""
    from pmo_agents.meeting_agent.tools import set_meeting_analysis_enabled
    keys = [k for k in dict.fromkeys(keys) if k in MEETING_TOOLS]
    if not keys:
        raise ValueError("Choose at least one tool your team meets in.")
    if not participants_told:
        raise ValueError("Confirm the people in these meetings know their transcripts are read.")
    conn.execute("UPDATE orgs SET pilot_meeting_tools = %s WHERE id = %s", (keys, org_id))
    set_meeting_analysis_enabled(conn, org_id, True)


# --- the outcome ----------------------------------------------------------------------------------

MAX_COMMITMENTS = 5


class OutcomeError(ValueError):
    """A problem with one field of the outcome form ("outcome", "leader" or "commitments")."""

    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field


def outcome(conn, org_id: str) -> dict | None:
    """{"outcome", "leader_user_id", "leader_email", "commitments"}, or None when not set."""
    row = conn.execute("SELECT pilot_outcome FROM orgs WHERE id = %s", (org_id,)).fetchone()
    value = row["pilot_outcome"] if row else None
    if not value:
        return None
    leader = conn.execute(
        "SELECT u.email FROM users u JOIN user_orgs uo ON uo.user_id = u.id WHERE u.id = %s AND uo.org_id = %s",
        (value.get("leader_user_id"), org_id),
    ).fetchone() if value.get("leader_user_id") else None
    return {**value, "leader_email": leader["email"] if leader else None}


def set_outcome(conn, org_id: str, text: str, leader_user_id: str | None, commitments: list[str]) -> None:
    import json
    text = " ".join((text or "").split())
    if not text:
        raise OutcomeError("outcome", "Say what the organization is trying to achieve.")
    if len(text) > 300:
        raise OutcomeError("outcome", "Keep the outcome to one or two sentences.")
    commitments = [" ".join(c.split())[:200] for c in commitments if c and c.strip()]
    if len(commitments) > MAX_COMMITMENTS:
        raise OutcomeError("commitments", f"List at most {MAX_COMMITMENTS} commitments; you have {len(commitments)}.")
    if leader_user_id and conn.execute(
            "SELECT 1 FROM user_orgs WHERE org_id = %s AND user_id = %s", (org_id, leader_user_id)).fetchone() is None:
        raise OutcomeError("leader", "The accountable leader must be a member of this organization.")
    conn.execute("UPDATE orgs SET pilot_outcome = %s::jsonb WHERE id = %s", (json.dumps(
        {"outcome": text, "leader_user_id": leader_user_id or None, "commitments": commitments}), org_id))


# --- coverage -------------------------------------------------------------------------------------

def _connected(conn, org_id: str) -> tuple[set[str], dict[str, set[str]]]:
    """(sources connected for the whole organization, sources each person has connected)."""
    org_wide, people = set(), {}
    for r in conn.execute(
            "SELECT connector_type, config FROM org_connectors WHERE org_id = %s AND enabled", (org_id,)).fetchall():
        kind = r["connector_type"].removesuffix("_signal")
        key = "jira" if kind.startswith("jira") else kind
        owner = (r["config"] or {}).get("owner_user_id")
        if key in SOURCES:
            if owner and SOURCES[key].personal:
                people.setdefault(str(owner), set()).add(key)
            else:
                org_wide.add(key)
    for table in ("user_email_connections", "user_calendar_connections", "user_docs_connections"):
        for r in conn.execute(
                f"SELECT DISTINCT c.user_id, c.provider FROM {table} c JOIN user_orgs uo ON uo.user_id = c.user_id "  # noqa: S608
                "WHERE uo.org_id = %s", (org_id,)).fetchall():
            key = {"microsoft": "microsoft_365", "google": "google_workspace"}.get(r["provider"])
            if key:
                people.setdefault(str(r["user_id"]), set()).add(key)
    return org_wide, people


def coverage(conn, org_id: str) -> dict | None:
    """What Ondatrace can and can't see in a pilot organization, so nobody assumes it sees everything:
    each person's role and their own connections among the chosen sources, and the gaps in plain words.
    None when the organization hasn't chosen its sources."""
    chosen = chosen_sources(conn, org_id)
    if chosen is None:
        return None
    org_wide, people = _connected(conn, org_id)
    members = conn.execute(
        "SELECT u.id, u.email, uo.work_role FROM user_orgs uo JOIN users u ON u.id = uo.user_id "
        "WHERE uo.org_id = %s ORDER BY lower(u.email)", (org_id,)).fetchall()
    personal = [k for k in chosen if SOURCES[k].personal]
    gaps = [f"Nobody has connected {SOURCES[k].label} yet." for k in chosen
            if not SOURCES[k].personal and k not in org_wide]
    rows = []
    for m in members:
        mine = people.get(str(m["id"]), set())
        missing = [SOURCES[k].label for k in personal if k not in mine]
        rows.append({"email": m["email"], "role": m["work_role"],
                     "connected": [SOURCES[k].label for k in personal if k in mine], "missing": missing})
        if missing:
            gaps.append(f"{m['email']} hasn't connected {' or '.join(missing)}.")
        if m["work_role"] is None:
            gaps.append(f"{m['email']} hasn't said whether they lead the portfolio or manage projects.")
    tools = meeting_tools(conn, org_id)
    if tools:
        from pmo_agents.meeting_agent.tools import is_meeting_analysis_enabled
        from pmo_agents.meeting_platforms.tools import org_connected_providers
        if not is_meeting_analysis_enabled(conn, org_id):
            gaps.append("Meeting transcripts are turned off, so no meetings are being read.")
        else:
            connected = org_connected_providers(conn, org_id)
            names = " or ".join(MEETING_TOOLS[t] for t in tools)
            for m in members:
                if not connected.get(str(m["id"]), set()) & set(tools):
                    gaps.append(f"{m['email']} hasn't connected {names}, so their meetings aren't read.")
    for p in conn.execute(
            "SELECT p.project_name FROM projects p WHERE p.org_id = %s AND p.status = 'finalized' AND NOT EXISTS ("
            "SELECT 1 FROM project_members pm WHERE pm.project_id = p.id AND pm.role = 'manager') "
            "ORDER BY lower(p.project_name)", (org_id,)).fetchall():
        gaps.append(f"{p['project_name']} has no project manager in Ondatrace, so it isn't on anyone's own Today.")
    return {"sources": [SOURCES[k].label for k in chosen], "members": rows, "gaps": gaps}

