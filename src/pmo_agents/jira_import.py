"""Connect a whole Jira site once, then import the projects a person picks.

The flow (Sources -> Connect Jira):
1. A person gives the site address, their email and an API token. Ondatrace checks it by listing the
   site's projects, then keeps it as one org-level connection (org_connectors category 'site',
   type 'jira_cloud_site', migration 104).
2. Ondatrace lists every live project the token can see. Projects with recent activity are
   pre-ticked; one whose name matches an existing Ondatrace project is offered as a link to it rather
   than a new project. Nothing is created until the person confirms (ADR-0005: Ondatrace proposes, a
   person confirms).
3. "Import selected" creates each new project ready to use (finalized, so the daily cycle runs; the
   person's tick is the confirmation, see ADR-0005's 2026-10-06 note) with
   what Jira already knows -- its name and description; the sponsor and target date are left for a
   person to fill in, never guessed -- and gives each project its own ordinary Jira connector, which
   the worker syncs every 15 minutes like one connected from the project page.
4. Projects left unticked are remembered as skipped. A daily worker job (jira_site_discovery) looks for
   projects added to Jira since, and Today asks about them.

A site is connected either with Atlassian sign-in (one click: OAuth, connectors/atlassian_oauth.py)
or, as a fallback, with an email and API token. Only the site connection holds credentials
(encrypted, like every connector); each project's connector records the site connection's id and
reads them from there, so reconnecting the site reaches every project and disconnecting stops them
all. That matters for sign-in: Atlassian replaces the refresh token on every refresh, so there can
only be one copy, saved the moment it changes.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

import httpx
from psycopg.types.json import Jsonb

from pmo_agents.analytics.tools import record_pilot_event
from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.connectors.jira_adapter import JiraProject, JiraSite, validate_jira_site
from pmo_agents.connectors.atlassian_oauth import AtlassianOAuthClient
from pmo_agents.connectors.sync import sync_ppm_tasks
from pmo_agents.connectors.tools import create_org_connector, fetch_connector_row
from pmo_agents.db import get_conn
from pmo_agents.connectors import org_credentials
from pmo_agents.encryption import encrypt_credentials_dict
from pmo_agents.workspace_discovery import name_similarity

SITE_TYPE = "jira_cloud_site"
PROJECT_TYPE = "jira_cloud_ppm"
# A person's own Atlassian sign-in with write scopes, used only to send changes they approved.
USER_TYPE = "jira_cloud_user"
# A project with an issue updated this recently is pre-ticked for import.
ACTIVE_DAYS = 90
# A name at least this similar to an existing Ondatrace project is offered as a link to it.
LINK_SIMILARITY = 0.75
# A signed-in site's access token is refreshed when it has less than this left.
REFRESH_MARGIN = timedelta(minutes=5)


def _site_row(conn, org_id: str, site_id: str) -> dict:
    row = fetch_connector_row(conn, org_id, site_id)
    if row is None or row["connector_type"] not in (SITE_TYPE, USER_TYPE):
        raise ValueError("That Jira connection doesn't exist.")
    return row


def _skipped(row: dict) -> set[str]:
    return set((row["config"] or {}).get("skipped_keys") or [])


def _expiring(credentials: dict, now: datetime | None = None) -> bool:
    return org_credentials.expiring(credentials, REFRESH_MARGIN, now)


def site_credentials(
    conn, org_id: str, site_id: str, oauth_client: AtlassianOAuthClient | None = None,
    connect: Callable = get_conn,
) -> dict:
    """The site connection's credentials, ready to use. A signed-in site whose access token is about
    to expire is refreshed first, on its own connection that commits straight away (`connect`), with
    the rows locked: the refresh token Atlassian just replaced is never lost to a later rollback, and
    two syncs refreshing at once take turns rather than spending the same refresh token twice.

    One sign-in can cover several sites, each saved with the same tokens and the same sign_in_id.
    Atlassian voids a refresh token once it's used, so every site of that sign-in is refreshed and
    saved together; otherwise refreshing one would break the others."""
    site_row = _site_row(conn, org_id, site_id)
    credentials = site_row["credentials"]
    if not credentials.get("refresh_token") or not _expiring(credentials):
        return credentials
    client = oauth_client or AtlassianOAuthClient()
    with connect() as own:
        current = org_credentials.renew(own, org_id, site_id, lambda c: client.refresh(c["refresh_token"]),
                                        needed=_expiring, shared_by="sign_in_id")
        own.commit()
    return current


def _site_client(conn, org_id: str, row: dict, transport: httpx.BaseTransport | None = None) -> JiraSite:
    return JiraSite.from_credentials(row["config"]["site_url"], site_credentials(conn, org_id, str(row["id"])), transport)


def site_connections(conn, org_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT id, display_name, config, last_synced_at, created_at FROM org_connectors "
        "WHERE org_id = %s AND connector_type = %s AND enabled ORDER BY created_at",
        (org_id, SITE_TYPE),
    ).fetchall()
    return [{**dict(r), "id": str(r["id"])} for r in rows]


def connect_site(
    conn, org_id: str, user_id: str, site_url: str, email: str, api_token: str,
    transport: httpx.BaseTransport | None = None,
) -> str:
    """Checks the token by listing the site's projects, then saves the connection. Connecting a site
    that's already connected replaces its credentials (a new token, say) everywhere they're used.
    Raises ValueError or ConnectorError with a message for the form."""
    site = validate_jira_site(site_url)
    with JiraSite(site, email, api_token, transport) as client:
        client.list_projects()
    return _save_site(conn, org_id, user_id, site, {"email": email.strip(), "api_token": api_token.strip()})


def connect_signed_in_sites(conn, org_id: str, user_id: str, sites: list[dict], tokens: dict) -> list[str]:
    """After Atlassian sign-in: saves a connection for each Jira site the person allowed (from
    AtlassianOAuthClient.jira_sites), all sharing the sign-in through one sign_in_id so they are
    refreshed together (site_credentials). Returns their ids."""
    sign_in_id = str(uuid.uuid4())
    ids = []
    for site in sites:
        try:
            url = validate_jira_site(site["url"])
        except ValueError:
            continue  # not an atlassian.net site; nothing Ondatrace can read
        ids.append(_save_site(conn, org_id, user_id, url, {**tokens, "cloud_id": site["cloud_id"]},
                              {"sign_in_id": sign_in_id}))
    return ids


def connect_personal(conn, org_id: str, user_id: str, sites: list[dict], tokens: dict) -> list[str]:
    """After a person's own Atlassian sign-in with write scopes: one connection per Jira site they
    allowed, owned by them (write_back writes only with the approver's own connection). Reconnecting
    replaces their tokens. Returns the connection ids."""
    sign_in_id = str(uuid.uuid4())
    ids = []
    for site in sites:
        try:
            url = validate_jira_site(site["url"])
        except ValueError:
            continue
        credentials = {**tokens, "cloud_id": site["cloud_id"]}
        existing = conn.execute(
            "SELECT id FROM org_connectors WHERE org_id = %s AND connector_type = %s "
            "AND config->>'owner_user_id' = %s AND config->>'site_url' = %s",
            (org_id, USER_TYPE, str(user_id), url),
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE org_connectors SET credentials = %s, enabled = true, updated_at = now(), "
                "config = config || %s WHERE id = %s",
                (Jsonb(encrypt_credentials_dict(credentials)), Jsonb({"sign_in_id": sign_in_id}), existing["id"]),
            )
            ids.append(str(existing["id"]))
        else:
            ids.append(create_org_connector(
                conn, org_id, None, USER_TYPE, "site",
                config={"site_url": url, "owner_user_id": str(user_id), "sign_in_id": sign_in_id},
                credentials=credentials, display_name=f"Jira for {site.get('name') or url}",
            ))
    return ids


def personal_connection(conn, org_id: str, user_id: str, site_url: str) -> dict | None:
    row = conn.execute(
        "SELECT id FROM org_connectors WHERE org_id = %s AND connector_type = %s AND enabled "
        "AND config->>'owner_user_id' = %s AND config->>'site_url' = %s",
        (org_id, USER_TYPE, str(user_id), site_url),
    ).fetchone()
    return fetch_connector_row(conn, org_id, str(row["id"])) if row else None


def _save_site(conn, org_id: str, user_id: str, site: str, credentials: dict, config: dict | None = None) -> str:
    existing = conn.execute(
        "SELECT id FROM org_connectors WHERE org_id = %s AND connector_type = %s AND config->>'site_url' = %s",
        (org_id, SITE_TYPE, site),
    ).fetchone()
    if existing:
        site_id = str(existing["id"])
        conn.execute(
            "UPDATE org_connectors SET credentials = %s, enabled = true, updated_at = now(), "
            "config = (config - 'sign_in_id') || %s WHERE id = %s",
            (Jsonb(encrypt_credentials_dict(credentials)), Jsonb(config or {}), site_id),
        )
        return site_id
    host = site.removeprefix("https://")
    return create_org_connector(
        conn, org_id, None, SITE_TYPE, "site",
        config={"site_url": site, "connected_by": user_id, "skipped_keys": [], **(config or {})},
        credentials=credentials, display_name=f"Jira ({host})",
    )


def disconnect_site(conn, org_id: str, site_id: str) -> None:
    """Removes the site connection and every project connector made from it. The projects and the
    issues already read stay."""
    _site_row(conn, org_id, site_id)
    conn.execute(
        "DELETE FROM org_connectors WHERE org_id = %s AND (id = %s OR config->>'site_connector_id' = %s)",
        (org_id, site_id, site_id),
    )


def _imported(conn, org_id: str, site_id: str) -> dict[str, dict]:
    """Project key -> the Ondatrace project its Jira connector belongs to."""
    rows = conn.execute(
        "SELECT oc.config->>'project_key' AS key, p.id, p.project_name FROM org_connectors oc "
        "JOIN projects p ON p.id = oc.project_id "
        "WHERE oc.org_id = %s AND oc.connector_type = %s AND oc.config->>'site_connector_id' = %s",
        (org_id, PROJECT_TYPE, site_id),
    ).fetchall()
    return {r["key"]: {"id": str(r["id"]), "name": r["project_name"]} for r in rows}


def _is_active(project: JiraProject, now: datetime) -> bool:
    if project.issue_count == 0:
        return False
    return project.last_issue_update is not None and now - project.last_issue_update <= timedelta(days=ACTIVE_DAYS)


def import_choices(
    conn, org_id: str, site_id: str, transport: httpx.BaseTransport | None = None,
    now: datetime | None = None,
) -> dict:
    """Every project on the site, each with what the import page should offer for it: already
    imported (and where), or a default of create / link to an existing project / skip."""
    now = now or datetime.now(timezone.utc)
    row = _site_row(conn, org_id, site_id)
    from pmo_agents import pilot_setup
    if not pilot_setup.read_allowed(conn, org_id, row["connector_type"]):
        raise ValueError("Jira isn't one of this pilot's chosen sources.")
    with _site_client(conn, org_id, row, transport) as client:
        projects = client.list_projects()
    imported = _imported(conn, org_id, site_id)
    skipped = _skipped(row)
    existing = [
        {"id": str(r["id"]), "name": r["project_name"]}
        for r in conn.execute(
            "SELECT id, project_name FROM projects WHERE org_id = %s AND status <> 'closed' ORDER BY project_name",
            (org_id,),
        ).fetchall()
    ]
    linked_ids = {p["id"] for p in imported.values()}
    choices = []
    for project in projects:
        entry = {"project": project, "active": _is_active(project, now), "imported_as": imported.get(project.key)}
        if entry["imported_as"] is None:
            match = max(
                (p for p in existing if p["id"] not in linked_ids),
                key=lambda p: name_similarity(p["name"], project.name), default=None,
            )
            if match and name_similarity(match["name"], project.name) >= LINK_SIMILARITY:
                entry["match"] = match
                entry["default"] = f"link:{match['id']}"
            elif entry["active"] and project.key not in skipped:
                entry["default"] = "create"
            else:
                entry["default"] = "skip"
        choices.append(entry)
    return {
        "site": row, "choices": choices, "existing_projects": existing,
        "new_count": sum(1 for c in choices if c["imported_as"] is None and c["default"] != "skip"),
    }


def _create_project(conn, org_id: str, project: JiraProject) -> str:
    confidence = {
        "project_name": "confirmed",
        "problem_statement": "inferred" if project.description else "unconfirmed",
        "sponsor": "unconfirmed",
        "target_completion_date": "unconfirmed",
    }
    from pmo_agents.billing.lite_store import check_lite_write
    from pmo_agents.billing.lite_policy import LiteCapability
    lite_decision = check_lite_write(conn, org_id, LiteCapability.CREATE_PROJECT)
    if lite_decision is not None and not lite_decision.allowed:
        raise ValueError(lite_decision.reason)

    row = conn.execute(
        "INSERT INTO projects (org_id, project_name, problem_statement, intake_confidence, status, finalized_at) "
        "VALUES (%s, %s, %s, %s::jsonb, 'finalized', now()) RETURNING id",
        (org_id, project.name[:200], project.description, json.dumps(confidence)),
    ).fetchone()
    return str(row["id"])


def import_projects(
    conn, org_id: str, site_id: str, actions: dict[str, str], user_id: str,
    transport: httpx.BaseTransport | None = None,
) -> dict:
    """Carries out the person's choices. `actions` maps a Jira project key to "create",
    "link:<project id>" or "skip". Each project is set up and read in its own savepoint, so one that
    fails (too many issues, say) is reported without undoing the others."""
    row = _site_row(conn, org_id, site_id)
    from pmo_agents import pilot_setup
    if not pilot_setup.read_allowed(conn, org_id, row["connector_type"]):
        raise ValueError("Jira isn't one of this pilot's chosen sources.")
    with _site_client(conn, org_id, row, transport) as client:
        by_key = {p.key: p for p in client.list_projects()}
    imported = _imported(conn, org_id, site_id)
    org_projects = {
        str(r["id"]) for r in conn.execute("SELECT id FROM projects WHERE org_id = %s", (org_id,)).fetchall()
    }
    done, failed = [], []
    skipped = _skipped(row)
    for key, action in actions.items():
        project = by_key.get(key)
        if project is None or key in imported:
            continue
        if action == "skip":
            skipped.add(key)
            continue
        skipped.discard(key)
        try:
            with conn.transaction():
                if action == "create":
                    project_id = _create_project(conn, org_id, project)
                elif action.startswith("link:") and action[5:] in org_projects:
                    project_id = action[5:]
                else:
                    continue
                connector_id = create_org_connector(
                    conn, org_id, project_id, PROJECT_TYPE, "ppm",
                    config={"site_url": row["config"]["site_url"], "project_key": key, "site_connector_id": site_id},
                    display_name=f"Jira {key}",  # credentials stay on the site connection
                )
                conn.execute(
                    "UPDATE projects SET plan_home = COALESCE(plan_home, %s) WHERE id = %s",
                    (f"connector:{connector_id}", project_id),
                )
                result = sync_ppm_tasks(conn, org_id, connector_id)
        except (ConnectorError, ValueError) as exc:
            failed.append({"key": key, "name": project.name, "reason": str(exc)})
            continue
        done.append({
            "key": key, "name": project.name, "project_id": project_id, "created": action == "create",
            "issues": result["tasks_created"] + result["tasks_updated"],
        })
    conn.execute(
        "UPDATE org_connectors SET config = config || %s, last_synced_at = now() WHERE id = %s",
        (Jsonb({"skipped_keys": sorted(skipped), "new_keys": []}), site_id),
    )
    if done:
        record_pilot_event(
            conn, org_id=org_id, user_id=user_id, event_name="jira_projects_imported",
            entity_type="org_connector", entity_id=site_id,
            metadata={"projects": len(done), "created": sum(1 for d in done if d["created"])},
        )
    return {"imported": done, "failed": failed}


def find_new_projects(conn, org_id: str, site_id: str, transport: httpx.BaseTransport | None = None,
                      now: datetime | None = None) -> list[str]:
    """Active projects on the site that are neither imported nor skipped, remembered on the site
    connection (config new_keys) so Today can ask about them without calling Jira."""
    offer = import_choices(conn, org_id, site_id, transport, now)
    skipped = _skipped(offer["site"])
    new_keys = sorted(
        c["project"].key for c in offer["choices"]
        if c["imported_as"] is None and c["active"] and c["project"].key not in skipped
    )
    conn.execute(
        "UPDATE org_connectors SET config = config || %s, last_synced_at = now() WHERE id = %s",
        (Jsonb({"new_keys": new_keys}), site_id),
    )
    return new_keys
