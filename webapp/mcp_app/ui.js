export function textNode(tag, text, parent, className = "") {
  const node = document.createElement(tag);
  node.textContent = text ?? "";
  if (className) node.className = className;
  parent.append(node);
  return node;
}

const PLAIN_LABELS = {
  at_risk:"At risk", on_track:"On track", off_track:"Off track", blocked:"Blocked", unknown:"Unknown",
  "no status yet":"No status report yet",
  outcome_follow_up:"Follow-through on a decision", contradiction:"Sources disagree",
  high:"High", medium:"Medium", low:"Low", critical:"Critical",
  open:"Open", in_progress:"In progress", not_started:"Not started", done:"Done", cancelled:"Cancelled",
};

// A saved status, kind or severity as plain words: a known label, or the value with underscores removed and a
// leading capital. Never shows a raw identifier such as outcome_follow_up.
export function plainLabel(value) {
  const text = String(value ?? "").trim();
  if (!text) return "";
  if (PLAIN_LABELS[text] || PLAIN_LABELS[text.toLowerCase()]) return PLAIN_LABELS[text] || PLAIN_LABELS[text.toLowerCase()];
  const words = text.replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

// A calendar date such as 2026-12-21 as "December 21, 2026". Anything else is shown as it came.
export function longDate(value) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(String(value ?? ""))) return String(value ?? "");
  const date = new Date(value + "T00:00:00Z");
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleDateString(undefined,
    {month:"long", day:"numeric", year:"numeric", timeZone:"UTC"});
}

export function formattedTime(value) {
  if (!value) return "Time unavailable";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Time unavailable" : date.toLocaleString(undefined,
    {month:"long",day:"numeric",year:"numeric",hour:"numeric",minute:"2-digit"});
}

// Saved findings are only as current as their sources. Say so plainly, and fold the detail away until asked for.
export function renderSourceHealth(health, parent, sourceAction) {
  if (!health || health.evidence_complete !== false) return;
  const box = textNode("div", "", parent, "source-warning");
  box.setAttribute("role", "status");
  textNode("p", health.warning || "Some sources may be out of date, so these findings may be incomplete.", box);
  const behind = health.sources_needing_attention || [];
  if (!behind.length) { sourceAction?.(box); return; }
  const details = textNode("details", "", box);
  textNode("summary", "Which sources", details);
  sourceAction?.(details);
  for (const source of behind) {
    const line = [source.source, source.project, source.reason].filter(Boolean).join(" — ");
    const last = source.last_successful_check ? " Last good check " + formattedTime(source.last_successful_check) + "." : "";
    textNode("p", line + "." + last, details, "muted");
  }
}


// Today's version: one quiet line in a person's words. The instruction written for the assistant stays in the tool answer.
export function renderTodayHealth(health, parent, sourceAction) {
  if (!health || health.evidence_complete !== false) return;
  const behind = health.sources_needing_attention || [];
  const total = Number.isInteger(health.sources_checked) ? health.sources_checked : null;
  let line;
  if (total === 0) line = "No sources are connected yet, so this reflects only what was added by hand.";
  else if (behind.length && total) line = behind.length + " of " + total + (total === 1 ? " source" : " sources") + " may be out of date.";
  else if (behind.length) line = behind.length === 1 ? "1 source may be out of date." : behind.length + " sources may be out of date.";
  else line = "Some sources may be out of date.";
  const box = textNode("div", "", parent, "source-warning");
  box.setAttribute("role", "status");
  textNode("p", line, box);
  if (!behind.length) { if (total === 0) sourceAction?.(box); return; }
  const details = textNode("details", "", box);
  textNode("summary", "Which sources", details);
  sourceAction?.(details);
  for (const source of behind) {
    const text = [source.source, source.project, source.reason].filter(Boolean).join(" — ");
    const last = source.last_successful_check ? " Last good check " + formattedTime(source.last_successful_check) + "." : "";
    textNode("p", text + "." + last, details, "muted");
  }
}

export function renderEvidence(values, panel) {
  for (const evidence of values) {
    const article = document.createElement("article");
    const heading = textNode("div", "", article, "source-heading");
    textNode("span", (evidence.source || "Source").slice(0, 1).toUpperCase(), heading, "source-dot").setAttribute("aria-hidden", "true");
    textNode("h3", evidence.source, heading);
    textNode("p", [evidence.author, evidence.when && formattedTime(evidence.when)].filter(Boolean).join(" · "), article, "muted");
    textNode("p", evidence.claim, article);
    if (evidence.quoted_source_data) {
      textNode("p", "Source passage", article, "muted");
      textNode("blockquote", evidence.quoted_source_data, article);
    }
    panel.append(article);
  }
}

export function countLabel(value, singular, plural = singular + "s") {
  return value + " " + (value === 1 ? singular : plural);
}

export function renderReasoning(values, parent) {
  const steps = Array.isArray(values) ? values.filter(item => typeof item?.step === "string" && item.step.trim()) : [];
  if (!steps.length) return;
  const details = textNode("details", "", parent, "connection-reasoning");
  textNode("summary", "How Ondatrace connected this (" + countLabel(steps.length, "step") + ")", details);
  const labels = new Map([["evidence", "From evidence"], ["inference", "Inference"], ["policy", "Policy"]]);
  for (const item of steps) {
    const line = textNode("p", "", details);
    const label = labels.get(item.basis) || "Unclassified";
    textNode("strong", label + ": ", line);
    line.append(document.createTextNode(item.step));
  }
}
