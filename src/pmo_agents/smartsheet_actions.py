"""Permission notes follow readable evidence back to its actual sheet; credentials stay with their owner."""
from uuid import UUID

from pmo_agents.connectors import smartsheet_access
from pmo_agents.connectors.tools import fetch_connector_row
from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.portfolio_intelligence.evidence_chain import source_links
from pmo_agents.source_access import can_see, message_readers


def sources(conn, org, member, finding):
    finding = str(UUID(finding))
    detail = AttentionView.for_member(conn, org, member).item("finding", finding)
    if not detail:
        raise PermissionError("This finding is unavailable.")
    if detail.get("takeaway_only"):
        return []
    links = source_links(conn, org, [("finding", finding)])[("finding", finding)]
    ids = []
    for link in links:
        if link.message_id:
            try:
                ids.append(str(UUID(link.message_id)))
            except ValueError:
                continue
    readers = message_readers(conn, org, ids)
    ids = [mid for mid in ids if can_see(readers.get(mid, frozenset()), member)]
    if not ids:
        return []
    return [dict(row) for row in conn.execute(
        "SELECT DISTINCT c.config->>'sheet_id' AS sheet_id, coalesce(c.config->>'region','us') AS region, "
        "m.external_id FROM inbox_messages m JOIN org_connectors c ON c.org_id=m.org_id AND c.id::text=m.external_source "
        "WHERE m.org_id=%s AND m.id=ANY(%s::uuid[]) AND c.connector_type='smartsheet_signal'",
        (org, ids)).fetchall()]


def check(conn, org, member, finding):
    evidence = sources(conn, org, member, finding)
    grouped = {}
    for row in evidence:
        key = (row["sheet_id"], row["region"])
        grouped.setdefault(key, [])
        external = str(row["external_id"] or "").split("@", 1)[0]
        if external.isdigit() and len(external) <= 20 and external not in grouped[key]:
            grouped[key].append(external)
    person = conn.execute("SELECT email FROM users WHERE id=%s", (member,)).fetchone()
    if not person:
        raise PermissionError("The signed-in account is unavailable.")
    plans = []
    for (sheet_id, region), row_ids in list(grouped.items())[:3]:
        own = conn.execute(
            "SELECT id FROM org_connectors WHERE org_id=%s AND connector_type='smartsheet_signal' AND enabled "
            "AND config->>'owner_user_id'=%s AND config->>'sheet_id'=%s AND coalesce(config->>'region','us')=%s "
            "ORDER BY id LIMIT 1", (org, member, sheet_id, region)).fetchone()
        if not own:
            plans.append({"sheet_id": sheet_id, "name": "Smartsheet plan", "state": "identity_unknown",
                          "can_edit_in_smartsheet": False, "can_update_from_ondatrace": False, "editors": [], "web_url": None,
                          "note": "Connect your own Smartsheet account to check your permissions for this plan."})
            continue
        connector = fetch_connector_row(conn, org, str(own["id"]))
        try:
            if not connector:
                raise ConnectorError("Connection unavailable.")
            plans.append(smartsheet_access.inspect_access(connector["config"], connector["credentials"], person["email"], row_ids))
        except ConnectorError:
            plans.append({"sheet_id":sheet_id,"name":"Smartsheet plan","state":"unknown","can_edit_in_smartsheet":False,"can_update_from_ondatrace":False,
                          "editors":[],"web_url":None,"note":"The source connection is unavailable. Check Sources before acting."})
    return {"organization_id": org, "viewer_user_id": member, "finding_id": finding, "plans": plans,
            "more_plans": len(grouped) > 3}
