"""Provider-agnostic per-project Connectors page (Phase 50) -- the first webapp UI for
org_connectors at all (previously 100% CLI-provisioned, see connectors/cli.py). A future
non-Slack connector's own "connect" flow reuses this same list/disconnect page.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.connectors.jira_adapter import validate_jira_cloud
from pmo_agents.connectors.sync import sync_ppm_tasks
from pmo_agents.connectors.tools import (
    create_org_connector,
    delete_org_connector,
    delete_org_level_connector,
    latest_sync_runs,
    list_connectors_for_project,
)
from webapp import queries
from webapp.auth import require_org_access, require_org_owner
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


@router.get("/orgs/{org_id}/projects/{project_id}/connectors")
def connectors_view(
    org_id: str, project_id: str, request: Request, error: str | None = None, message: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    connectors = list_connectors_for_project(conn, org_id, project_id)
    runs = latest_sync_runs(conn, [c["id"] for c in connectors])
    for c in connectors:
        run = runs.get(str(c["id"]))
        # The connector's own plain message (a ConnectorError); any other failure gets a generic line,
        # since raw exception text can carry database details members shouldn't see.
        failed = run and run["status"] == "failed"
        kind, _, text = (run["error"] or "").partition(": ") if failed else ("", "", "")
        c["sync_problem"] = (text if kind == "ConnectorError" and text else
                             "The last sync didn't finish. Ondatrace will try again." if failed else None)
    return templates.TemplateResponse(
        request, "connectors.html",
        {"org_id": org_id, "project": project, "connectors": connectors, "error": error, "message": message},
    )


def _jira_form(request: Request, org_id: str, project: dict, error: str | None = None, values: dict | None = None):
    return templates.TemplateResponse(
        request, "jira_connect.html", {"org_id": org_id, "project": project, "error": error, "values": values or {}},
    )


@router.get("/orgs/{org_id}/projects/{project_id}/connectors/jira/connect")
def jira_connect_form(
    org_id: str, project_id: str, request: Request, error: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    return _jira_form(request, org_id, project, error)


@router.post("/orgs/{org_id}/projects/{project_id}/connectors/jira/connect")
def jira_connect_submit(
    org_id: str, project_id: str, request: Request,
    site_url: str = Form(...), project_key: str = Form(...), email: str = Form(...), api_token: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    """Saves a read-only Jira Cloud connection only if a first sync works, so a wrong address or
    token never leaves a half-set-up connector behind. The worker keeps it in sync after that."""
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    back = f"/orgs/{org_id}/projects/{project_id}/connectors"
    try:
        site, key = validate_jira_cloud(site_url, project_key)
        with conn.transaction():
            connector_id = create_org_connector(
                conn, org_id, project_id, "jira_cloud_ppm", "ppm",
                config={"site_url": site, "project_key": key},
                credentials={"email": email.strip(), "api_token": api_token.strip()},
                display_name=f"Jira {key}",
            )
            result = sync_ppm_tasks(conn, org_id, connector_id)
            if not result["synced"]:
                raise ValueError("Jira isn't one of this pilot's chosen sources.")
    except (ValueError, ConnectorError) as exc:
        # Shown again with what was typed (never the token), so a typo isn't a full re-entry.
        return _jira_form(request, org_id, project, str(exc),
                          {"site_url": site_url, "project_key": project_key, "email": email})
    count = result["tasks_created"] + result["tasks_updated"]
    message = f"Connected Jira {key}: {count} issue{'' if count == 1 else 's'} read. It syncs every 15 minutes from now on."
    return RedirectResponse(url=f"{back}?message={quote(message)}", status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/connectors/{org_connector_id}/disconnect")
def disconnect_connector_view(
    org_id: str, project_id: str, org_connector_id: str,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    delete_org_connector(conn, org_id, project_id, org_connector_id)
    return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}/connectors", status_code=303)


@router.post("/orgs/{org_id}/connectors/{org_connector_id}/disconnect")
def disconnect_org_level_connector_view(
    org_id: str, org_connector_id: str, back: str = Form(""),
    user=Depends(require_org_owner), conn=Depends(get_db),
):
    """Org-level counterpart, for a category='signal' connector (project_id IS NULL) -- lives here
    alongside the project-scoped disconnect route since both are generic connector CRUD, not
    Slack-specific.

    What a removed channel already sent stays, except from a private Slack channel: once removed,
    its membership can no longer be re-checked, so its messages are hidden from everyone rather than
    left open to whoever was a member at the time (connectors/slack_private.py)."""
    row = conn.execute(
        "SELECT connector_type, config FROM org_connectors WHERE id = %s AND org_id = %s AND project_id IS NULL",
        (org_connector_id, org_id),
    ).fetchone()
    private = bool(row and row["connector_type"] == "slack_signal" and (row["config"] or {}).get("is_private"))
    if private:
        conn.execute(
            "UPDATE inbox_messages SET access_mode = 'revoked' WHERE org_id = %s AND external_source = %s "
            "AND access_mode = 'restricted'", (org_id, str(org_connector_id)))
    removed = delete_org_level_connector(conn, org_id, org_connector_id)
    if back in ("sources", "slack"):
        name = "#" + ((row["config"] or {}).get("channel_name") or "channel") if row else "That source"
        message = (f"Removed {name}. " + ("What it already sent is now hidden from everyone."
                   if private else "What it already sent stays.")) if removed else "That source was already removed."
        destination = "sources/slack" if back == "slack" else "sources"
        return RedirectResponse(url=f"/orgs/{org_id}/{destination}?message={quote(message)}", status_code=303)
    return RedirectResponse(url=f"/orgs/{org_id}/getting-started", status_code=303)

