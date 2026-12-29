"""Project Import from CSV/Excel or Plane JSON (Phase 57) -- a file-based way to bring an existing project in
from another PM tool's export (Jira, Azure DevOps, Monday, Smartsheet, MS Project, or anything
else exporting CSV/XLSX), instead of building a live API connector for each one. On-demand only:
upload -> map columns -> confirm, in three requests. No entitlement gate -- this is plain,
deterministic CRUD (parsing + upserts), the same "no judgment call, no LLM" reasoning schedule.py's
own creation routes already rely on.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse

from pmo_agents.project_import.mapping import (
    AGILE_TARGET_FIELDS,
    WATERFALL_TARGET_FIELDS,
    MissingRequiredMappingError,
    apply_mapping,
)
from pmo_agents.project_import.parsers import TooManyRowsError, parse_upload
from pmo_agents.project_import.plane import InvalidPlaneExport
from pmo_agents.project_import.profiles import KNOWN_PROFILES, detect_profile
from pmo_agents.project_import.tools import (
    create_milestone_from_import,
    create_project_from_import,
    delete_staged_upload,
    fetch_import_lineage_projects,
    fetch_project_import_mode,
    fetch_staged_upload,
    link_imported_hierarchy,
    record_import_lineage,
    stage_upload,
    upsert_backlog_item_from_import,
    upsert_task_from_import,
)
from webapp import queries
from webapp.auth import require_org_access
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


@router.get("/orgs/{org_id}/projects/import")
def project_import_start_form(
    org_id: str, request: Request, error: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    lineage_projects = fetch_import_lineage_projects(conn, org_id)
    return templates.TemplateResponse(
        request, "project_import_start.html",
        {"org_id": org_id, "lineage_projects": lineage_projects, "error": error},
    )


@router.post("/orgs/{org_id}/projects/import/upload")
async def project_import_upload_submit(
    org_id: str, request: Request, file: UploadFile,
    import_kind: str = Form("new"), mode: str = Form("waterfall"),
    project_name: str = Form(""), target_project_id: str = Form(""),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    start_url = f"/orgs/{org_id}/projects/import"

    resolved_target_project_id: str | None = None
    if import_kind == "refresh":
        resolved_target_project_id = target_project_id.strip() or None
        if not resolved_target_project_id:
            return RedirectResponse(
                url=f"{start_url}?error={quote('Pick a project to refresh.')}", status_code=303
            )
        resolved_mode = fetch_project_import_mode(conn, org_id, resolved_target_project_id)
        if resolved_mode is None:
            return RedirectResponse(
                url=f"{start_url}?error={quote('That project was not previously imported via this feature.')}",
                status_code=303,
            )
    else:
        if mode not in ("agile", "waterfall"):
            mode = "waterfall"
        resolved_mode = mode
        if not project_name.strip():
            return RedirectResponse(
                url=f"{start_url}?error={quote('Enter a name for the new project.')}", status_code=303
            )

    raw_bytes = await file.read()
    try:
        headers, rows = parse_upload(file.filename or "upload.csv", raw_bytes)
    except InvalidPlaneExport:
        message = ("Choose a Plane work item export for one project. Check for missing names, "
                   "states, duplicate IDs or invalid dates. Use the original CSV or JSON file.")
        return RedirectResponse(url=f"{start_url}?error={quote(message)}", status_code=303)
    except TooManyRowsError as exc:
        return RedirectResponse(url=f"{start_url}?error={quote(str(exc))}", status_code=303)
    except Exception:
        return RedirectResponse(
            url=f"{start_url}?error={quote('Could not read the file. Choose CSV, XLSX or Plane work item JSON.')}",
            status_code=303,
        )
    if not headers or not rows:
        return RedirectResponse(
            url=f"{start_url}?error={quote('That file has no data rows to import.')}", status_code=303
        )

    detected_profile = detect_profile(headers)
    upload_id = stage_upload(
        conn, org_id, user["id"], resolved_target_project_id, resolved_mode,
        file.filename or "upload", headers, rows, detected_profile,
    )
    # New-project imports carry the chosen project_name forward via the query string -- the
    # staging row itself has no project_name column (only an existing project's real name once
    # created), so this is the simplest way to keep it alive across the map step.
    map_url = f"/orgs/{org_id}/projects/import/{upload_id}/map"
    if resolved_target_project_id is None:
        map_url += f"?project_name={quote(project_name.strip())}"
    return RedirectResponse(url=map_url, status_code=303)


@router.get("/orgs/{org_id}/projects/import/{upload_id}/map")
def project_import_map_form(
    org_id: str, upload_id: str, request: Request, project_name: str = "", error: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    upload = fetch_staged_upload(conn, org_id, upload_id)
    if upload is None:
        raise HTTPException(status_code=404, detail="upload not found")

    target_fields = AGILE_TARGET_FIELDS if upload["mode"] == "agile" else WATERFALL_TARGET_FIELDS
    profile = KNOWN_PROFILES.get(upload["detected_profile"]) if upload["detected_profile"] else None
    suggested_map = (profile or {}).get(upload["mode"], {}) if profile else {}

    return templates.TemplateResponse(
        request, "project_import_map.html",
        {
            "org_id": org_id, "upload": upload, "target_fields": target_fields,
            "headers": upload["headers"], "preview_rows": upload["raw_rows"][:5],
            "detected_profile_label": (profile or {}).get("display_name"),
            "suggested_map": suggested_map, "project_name": project_name, "error": error,
        },
    )


@router.post("/orgs/{org_id}/projects/import/{upload_id}/confirm")
async def project_import_confirm_submit(
    org_id: str, upload_id: str, request: Request, project_name: str = Form(""),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    upload = fetch_staged_upload(conn, org_id, upload_id)
    if upload is None:
        raise HTTPException(status_code=404, detail="upload not found")

    map_url = f"/orgs/{org_id}/projects/import/{upload_id}/map"
    form = await request.form()
    target_fields = AGILE_TARGET_FIELDS if upload["mode"] == "agile" else WATERFALL_TARGET_FIELDS
    column_map = {
        field: form.get(f"map_{field}") for field in target_fields if form.get(f"map_{field}")
    }

    profile = KNOWN_PROFILES.get(upload["detected_profile"]) if upload["detected_profile"] else None
    type_value_map = (profile or {}).get("type_value_map") if profile else None

    try:
        records = apply_mapping(upload["raw_rows"], column_map, upload["mode"], type_value_map)
    except MissingRequiredMappingError as exc:
        return RedirectResponse(url=f"{map_url}?error={quote(str(exc))}", status_code=303)

    target_project_id = upload["target_project_id"]
    source_label = (profile or {}).get("display_name") if profile else None
    if target_project_id is None:
        name = project_name.strip() or upload["filename"]
        target_project_id = create_project_from_import(conn, org_id, name)

    imported_count = 0
    imported_tasks = []
    for record in records:
        if upload["mode"] == "agile":
            upsert_backlog_item_from_import(conn, target_project_id, record)
        else:
            if record.get("is_milestone"):
                create_milestone_from_import(conn, target_project_id, record)
            else:
                task_id, _ = upsert_task_from_import(conn, target_project_id, record, source_label)
                imported_tasks.append({
                    "task_id": task_id, "external_id": record.get("external_id"),
                    "parent_id": record.get("parent_id"), "outline_level": record.get("outline_level"),
                })
        imported_count += 1
    link_imported_hierarchy(conn, target_project_id, imported_tasks)

    record_import_lineage(conn, target_project_id, org_id, upload["mode"], source_label)
    delete_staged_upload(conn, upload_id)

    return RedirectResponse(
        url=f"/orgs/{org_id}/projects/{target_project_id}?imported={imported_count}", status_code=303
    )
