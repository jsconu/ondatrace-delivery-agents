// Shape checks happen before rendering or changing the previous-view watermark. Authorization stays on the server.
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const instant = value => typeof value === "string" && /(Z|[+-]\d{2}:\d{2})$/.test(value) && Number.isFinite(Date.parse(value));
const text = value => value == null || typeof value === "string";

export function validateProjectStatus(data) {
  const fail = () => { throw new Error("Ondatrace returned an incomplete project record. Refresh saved records or open the web app."); };
  if (!data || data.project_status_version !== 1 || !uuid.test(data.project_id || "") || !instant(data.loaded_at) ||
      typeof data.name !== "string" || typeof data.health !== "string" || typeof data.status_stale !== "boolean" ||
      !text(data.status_as_of) || !text(data.status_summary) || !text(data.target_completion_date) ||
      data.web_path !== "/orgs/" + data.organization_id + "/projects/" + data.project_id) fail();
  for (const [field, maximum] of [["milestones",10],["open_risks",5],["open_issues",5],["decisions",5],["attention",7],["changes",5]]) {
    if (!Array.isArray(data[field]) || data[field].length > maximum || data[field].some(item=>!item || typeof item !== "object" || Array.isArray(item))) fail();
  }
  for (const [field, listed] of [["risk_count","open_risks"],["issue_count","open_issues"],["decision_count","decisions"],
                               ["milestone_count","milestones"],["attention_count","attention"],["change_count","changes"]]) {
    if (!Number.isSafeInteger(data[field]) || data[field] < data[listed].length) fail();
  }
  for (const item of [...data.decisions,...data.attention,...data.changes]) {
    if (!["finding","proposal","decision"].includes(item.item_type) || !uuid.test(item.item_id || "")) fail();
  }
  if (data.milestones.some(m=>!text(m.name)||!text(m.owner)||!text(m.status)||!text(m.target_date)) ||
      data.open_risks.some(r=>!text(r.risk_description)||!text(r.severity)||!text(r.suggested_action)) ||
      data.open_issues.some(r=>!text(r.issue_description)||!text(r.severity)||!text(r.suggested_action))) fail();
  if (!data.source_health || typeof data.source_health.evidence_complete !== "boolean" ||
      !Array.isArray(data.source_health.sources_needing_attention) ||
      (!data.source_health.evidence_complete && typeof data.source_health.warning !== "string")) fail();
  if (!instant(data.changes_until) || (data.changes_since != null && !instant(data.changes_since)) ||
      !Number.isSafeInteger(data.changes_page_offset) || data.changes_page_offset < 0 ||
      (data.changes_next_before_id != null && !uuid.test(data.changes_next_before_id))) fail();
  const shown = data.changes_page_offset + data.changes.length;
  if (shown > data.change_count || (data.changes_next_before_id == null && shown !== data.change_count) ||
      (data.changes_next_before_id != null && (!data.changes.length || shown >= data.change_count ||
       data.changes_next_before_id !== data.changes.at(-1).item_id))) fail();
  return data;
}
