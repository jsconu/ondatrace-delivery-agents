"""Storing and reading the industry watch profile and the items it finds (migration 071)."""

from __future__ import annotations

from psycopg.types.json import Jsonb

PROFILE_FIELDS = ("industry", "customers", "vendors", "competitors", "topics", "regions")
KINDS = ("regulation", "vendor", "security", "market", "competitor", "customer", "other")
KIND_LABELS = {
    "regulation": "Regulation", "vendor": "Vendor news", "security": "Security", "market": "Market trend",
    "competitor": "Competitor", "customer": "Customer news", "other": "Industry news",
}


WEIGHTS = ("less", "normal", "more")


def fetch_profile(conn, org_id: str) -> dict:
    row = conn.execute("SELECT * FROM industry_watch_profiles WHERE org_id = %s", (org_id,)).fetchone()
    if row:
        return dict(row)
    return {"org_id": org_id, "enabled": False, **{f: None for f in PROFILE_FIELDS}, "last_run_at": None, "kind_weights": {}}


def save_weights(conn, org_id: str, weights: dict) -> None:
    clean = {k: w for k, w in weights.items() if k in KINDS and w in ("less", "more")}
    conn.execute(
        "INSERT INTO industry_watch_profiles (org_id, kind_weights) VALUES (%s, %s) "
        "ON CONFLICT (org_id) DO UPDATE SET kind_weights = EXCLUDED.kind_weights, updated_at = now()",
        (org_id, Jsonb(clean)),
    )


def add_to_profile(conn, org_id: str, field: str, value: str) -> None:
    """Append a suggestion to one profile field (a comma-separated list)."""
    if field not in PROFILE_FIELDS:
        raise ValueError(field)
    current = fetch_profile(conn, org_id).get(field) or ""
    items = [x.strip() for x in current.split(",") if x.strip()]
    if value.strip() and value.strip().lower() not in {x.lower() for x in items}:
        items.append(value.strip())
    conn.execute(
        f"INSERT INTO industry_watch_profiles (org_id, {field}) VALUES (%s, %s) "  # noqa: S608 -- field is whitelisted
        f"ON CONFLICT (org_id) DO UPDATE SET {field} = EXCLUDED.{field}, updated_at = now()",
        (org_id, ", ".join(items)[:1000]),
    )


_TOOL_VENDORS = {
    "jira": "Atlassian (Jira)", "confluence": "Atlassian (Confluence)", "slack": "Slack", "salesforce": "Salesforce",
    "smartsheet": "Smartsheet", "asana": "Asana", "monday": "monday.com", "github": "GitHub", "teams": "Microsoft Teams",
}


def suggestions(conn, org_id: str, profile: dict) -> list[dict]:
    """What Ondatrace suggests watching, from the org's own data, minus what's already watched:
    active projects not named in topics, and the vendors of the tools the org has connected."""
    watched = " ".join((profile.get(f) or "") for f in PROFILE_FIELDS).lower()
    out = []
    for p in active_projects(conn, org_id):
        if p["name"].lower() not in watched:
            out.append({"field": "topics", "value": p["name"], "why": "An active project"})
    types = conn.execute("SELECT DISTINCT connector_type FROM org_connectors WHERE org_id = %s", (org_id,)).fetchall()
    for r in types:
        vendor = _TOOL_VENDORS.get((r["connector_type"] or "").lower())
        if vendor and vendor.lower() not in watched:
            out.append({"field": "vendors", "value": vendor, "why": "A tool your teams use"})
    if not profile.get("competitors"):
        out.append({"field": None, "value": "Name your competitors", "why": "Competitor moves are often the earliest warning"})
    return out[:6]


def save_profile(conn, org_id: str, enabled: bool, values: dict) -> None:
    clean = {f: ((values.get(f) or "").strip()[:1000] or None) for f in PROFILE_FIELDS}
    conn.execute(
        "INSERT INTO industry_watch_profiles (org_id, enabled, industry, customers, vendors, competitors, topics, regions) "
        "VALUES (%(org_id)s, %(enabled)s, %(industry)s, %(customers)s, %(vendors)s, %(competitors)s, %(topics)s, %(regions)s) "
        "ON CONFLICT (org_id) DO UPDATE SET enabled = EXCLUDED.enabled, industry = EXCLUDED.industry, "
        "customers = EXCLUDED.customers, vendors = EXCLUDED.vendors, competitors = EXCLUDED.competitors, "
        "topics = EXCLUDED.topics, regions = EXCLUDED.regions, updated_at = now(), "
        # Turning the watch off also drops a check that was waiting for the worker.
        "check_requested_at = CASE WHEN EXCLUDED.enabled THEN industry_watch_profiles.check_requested_at END",
        {"org_id": org_id, "enabled": enabled, **clean},
    )


def ran_recently(conn, org_id: str, minutes: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM industry_watch_profiles WHERE org_id = %s AND last_run_at > now() - make_interval(mins => %s)",
        (org_id, minutes),
    ).fetchone()
    return row is not None


# The worker job that runs a check an Owner asked for with "Check now" (pmo_agents/worker/jobs.py).
REQUESTED_CHECK_JOB = "industry_watch_requested"


def request_check(conn, org_id: str) -> bool:
    """Ask the background worker for a check. False when the watch is off or one is already waiting."""
    row = conn.execute(
        "UPDATE industry_watch_profiles SET check_requested_at = now() "
        "WHERE org_id = %s AND enabled AND check_requested_at IS NULL RETURNING org_id",
        (org_id,),
    ).fetchone()
    return row is not None


def clear_check_request(conn, org_id: str) -> None:
    conn.execute("UPDATE industry_watch_profiles SET check_requested_at = NULL WHERE org_id = %s", (org_id,))


def check_state(conn, org_id: str) -> dict:
    """What the page says about "Check now": when a waiting check was asked for, and how the most
    recent requested check ended (its job_runs row), so the result is still there after a reload."""
    profile = conn.execute(
        "SELECT check_requested_at FROM industry_watch_profiles WHERE org_id = %s", (org_id,)
    ).fetchone()
    last = conn.execute(
        "SELECT status, finished_at, result FROM job_runs WHERE job_name = %s AND scope_key = %s "
        "ORDER BY started_at DESC LIMIT 1",
        (REQUESTED_CHECK_JOB, org_id),
    ).fetchone()
    return {
        "requested_at": profile["check_requested_at"] if profile else None,
        "last": dict(last) if last else None,
    }


def mark_run(conn, org_id: str) -> None:
    conn.execute("UPDATE industry_watch_profiles SET last_run_at = now() WHERE org_id = %s", (org_id,))


def active_projects(conn, org_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT id, project_name FROM projects WHERE org_id = %s AND status = 'finalized' ORDER BY project_name",
        (org_id,),
    ).fetchall()
    return [{"id": str(r["id"]), "name": r["project_name"]} for r in rows]


def known_urls(conn, org_id: str) -> set[str]:
    return {r["url"] for r in conn.execute("SELECT url FROM industry_items WHERE org_id = %s", (org_id,)).fetchall()}


def save_item(conn, org_id: str, item: dict) -> str | None:
    row = conn.execute(
        "INSERT INTO industry_items (org_id, url, title, source_name, published, kind, urgency, summary, "
        "why_it_matters, suggested_action, influence, people_side, project_ids) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::uuid[]) "
        "ON CONFLICT (org_id, url) DO NOTHING RETURNING id",
        (org_id, item["url"], item["title"], item.get("source_name"), item.get("published"), item["kind"],
         item["urgency"], item["summary"], item["why_it_matters"], item["suggested_action"],
         item["influence"], Jsonb(item.get("people_side") or []), item["project_ids"]),
    ).fetchone()
    return str(row["id"]) if row else None


def open_items(conn, org_id: str, status: str = "open", limit: int = 50) -> list[dict]:
    """Items as stored, newest first with action items ahead. Brief (brief.py) applies the org's
    section weights; read the brief rather than this for anything shown to people."""
    rows = conn.execute(
        """
        SELECT i.*, COALESCE(
          (SELECT json_agg(json_build_object('id', p.id, 'name', p.project_name) ORDER BY p.project_name)
           FROM projects p WHERE p.id = ANY(i.project_ids) AND p.org_id = i.org_id), '[]'::json) AS projects
        FROM industry_items i
        WHERE i.org_id = %s AND i.status = %s
        ORDER BY (i.urgency = 'act') DESC, i.found_at DESC
        LIMIT %s
        """,
        (org_id, status, limit),
    ).fetchall()
    return [{**dict(r), "kind_label": KIND_LABELS.get(r["kind"], r["kind"])} for r in rows]


def project_ids_of(item: dict) -> set[str]:
    """The project ids a Today item or an industry prompt is about."""
    ids = item.get("project_ids") or [p.get("id") for p in item.get("projects") or []]
    return {str(i) for i in ids if i}


def attach_prompts(prompts: list[dict], items: list[dict], per_item: int = 2) -> list[dict]:
    """Put each industry prompt inside the Today suggestions about the same projects
    (item["industry_prompts"]), so outside changes show up where the work is. Returns the prompts
    that matched no suggestion; Today shows those as suggestions of their own."""
    unmatched = []
    for prompt in prompts:
        targets = project_ids_of(prompt)
        placed = False
        for item in items:
            if targets & project_ids_of(item) and len(item.setdefault("industry_prompts", [])) < per_item:
                item["industry_prompts"].append(prompt)
                placed = True
        if not placed:
            unmatched.append(prompt)
    return unmatched


def set_status(conn, org_id: str, item_id: str, status: str) -> bool:
    result = conn.execute(
        "UPDATE industry_items SET status = %s WHERE id = %s AND org_id = %s", (status, item_id, org_id),
    )
    return result.rowcount > 0
