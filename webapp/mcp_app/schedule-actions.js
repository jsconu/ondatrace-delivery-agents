import { textNode } from "./ui.js";

function displayDate(value) {
  if (!value) return "No date set";
  const date = new Date(value + "T00:00:00Z");
  if (!Number.isFinite(date.getTime())) return value;
  return date.toLocaleDateString(undefined, {month:"long", day:"numeric", year:"numeric", timeZone:"UTC"});
}

function formUnder(label, panel, help = "") {
  const fold = textNode("section", "", panel, "schedule-action");
  const toggle = textNode("button", label, fold);
  toggle.type = "button";
  toggle.setAttribute("aria-expanded", "false");
  const form = textNode("form", "", fold);
  if (help) textNode("p", help, form, "action-help");
  form.hidden = true;
  toggle.onclick = () => {
    form.hidden = !form.hidden;
    toggle.setAttribute("aria-expanded", String(!form.hidden));
  };
  const status = textNode("p", "", fold);
  status.setAttribute("role", "status");
  return { form, status, toggle, fold };
}

function field(form, label, tag, type) {
  const node = textNode(tag, "", textNode("label", label, form));
  if (type) node.type = type;
  node.required = true;
  return node;
}

function shift(from, to) {
  if (!from) return "";
  const days = Math.round((Date.parse(to + "T00:00:00Z") - Date.parse(from + "T00:00:00Z")) / 86400000);
  const size = Math.abs(days) + (Math.abs(days) === 1 ? " day" : " days");
  return " (" + size + (days > 0 ? " later" : " earlier") + ")";
}

// Changing a target date: the reason for the change sits at the top of the form, a date is suggested when the
// server has an honest basis for one, and the people worth checking with are listed. Picking a date checks linked
// projects straight away, so the only button is Save. Nothing is saved until it is pressed.
export function forecastForm(project, panel, call, identity, requestId, renderImpact, label = "Change the target date in Ondatrace", canSave = true, guide = null) {
  const current = project.target_completion_date || "";
  const {form, status, toggle, fold} = formUnder(label, panel,
    "This date is stored only in Ondatrace. Jira, Smartsheet and your other tools keep their own dates, so update those yourself.");
  if (guide?.headline) {
    const why = textNode("div", "", form, "forecast-context");
    textNode("strong", guide.headline, why);
    if (guide.why) textNode("p", guide.why, why);
  }
  textNode("p", "Target date in Ondatrace today: " + displayDate(current) + ".", form, "forecast-current");
  if (guide?.align?.length) {
    textNode("p", "This date is yours to change. Others depend on it, so reach out to these people first:", form, "action-help");
    const people = textNode("ul", "", form, "forecast-align");
    for (const person of guide.align) textNode("li", person.name + " · " + person.why, people);
    textNode("p", "You don't have to wait for a reply to save. To ask now, use the other actions on this finding.", form, "action-help");
  }
  const date = field(form, "New target date", "input", "date");
  const suggested = project.suggested_date && project.suggested_date !== current ? project.suggested_date : "";
  date.value = suggested || current;
  if (suggested) textNode("p", "Suggested: " + displayDate(suggested) + ". " + (project.suggested_reason || "") + " Change it if you know better.", form, "action-help forecast-suggestion");
  const hint = textNode("p", "", form, "action-help");
  const impact = textNode("div", "", form);
  const button = textNode("button", "Save new target date", form);
  button.type = "button";
  button.disabled = true;
  let checked = "", retryId = "", round = 0, timer = 0;
  const idle = () => {
    hint.textContent = !date.value || date.value === current ? "Pick a different date to see what it affects. Nothing is saved until you press Save." : "";
  };
  const check = async () => {
    const newDate = date.value, mine = ++round;
    checked = retryId = "";
    button.disabled = true;
    impact.replaceChildren();
    status.textContent = "";
    idle();
    if (!newDate || newDate === current) return;
    hint.textContent = "Checking projects linked to this one…";
    try {
      const receipt = await call("forecast_date", {...identity, project_id:project.project_id, current_date:current,
        new_date:newDate, mode:"preview", request_id:""});
      if (!form.isConnected || mine !== round) return;
      if (receipt.organization_id !== identity.expected_org_id || receipt.viewer_user_id !== identity.expected_user_id ||
          receipt.project_id !== project.project_id || receipt.current_date !== current || receipt.new_date !== newDate ||
          receipt.mode !== "preview") throw new Error("Refresh the project to verify this change.");
      checked = newDate;
      retryId = requestId();
      textNode("h4", "Not saved yet.", impact);
      textNode("p", project.name + " target date: " + displayDate(current) + " → " + displayDate(newDate) + shift(current, newDate) + ".", impact, "forecast-current");
      const linked = receipt.impact?.downstream_projects_checked || 0, hits = receipt.impact?.possible_conflicts?.length || 0;
      const counted = "Ondatrace checked " + linked + " linked " + (linked === 1 ? "project" : "projects") + ". ";
      textNode("p", !linked ? "Ondatrace has no linked projects to check, so it has nothing else to flag." :
        counted + (hits ? "The ones below have dates before the new target." : "None have dates before the new target."), impact);
      renderImpact(receipt.impact, impact);
      textNode("p", "Save changes the date in Ondatrace only and records it under your name in the decision history.", impact);
      hint.textContent = "";
      if (!canSave) status.textContent = "Saving needs Decide permission for your connection and approval from your organization.";
      button.disabled = !canSave;
    } catch (error) {
      if (mine !== round) return;
      hint.textContent = "";
      status.textContent = error.message;
    }
  };
  date.oninput = () => {
    round++;
    checked = retryId = "";
    button.disabled = true;
    clearTimeout(timer);
    timer = setTimeout(check, 400);
  };
  date.onchange = () => { clearTimeout(timer); check(); };
  const opened = toggle.onclick;
  toggle.onclick = () => {
    opened();
    if (form.hidden) return;
    fold.scrollIntoView({block:"start"});
    if (!checked) check();
  };
  idle();
  form.fold = fold;
  button.onclick = async event => {
    event.preventDefault();
    if (button.disabled || !form.reportValidity() || checked !== date.value) return;
    const newDate = date.value;
    button.disabled = date.disabled = true;
    try {
      const receipt = await call("forecast_date", {...identity, project_id:project.project_id, current_date:current,
        new_date:newDate, mode:"save", request_id:retryId});
      if (!form.isConnected) return;
      if (receipt.duplicate) throw new Error("This request was already recorded. Refresh project status to see the saved date.");
      if (receipt.organization_id !== identity.expected_org_id || receipt.viewer_user_id !== identity.expected_user_id ||
          receipt.project_id !== project.project_id || receipt.current_date !== current || receipt.new_date !== newDate ||
          receipt.mode !== "save") throw new Error("Refresh the project to verify this change.");
      if (!receipt.proposal_id || !receipt.changed_by) throw new Error("Refresh to verify the saved forecast.");
      status.textContent = receipt.changed_by + " changed the Ondatrace target date to " + displayDate(newDate) + ". Your other tools weren't changed.";
      const targetLine = panel.querySelector(".forecast-value");
      if (targetLine) targetLine.textContent = "Target completion: " + displayDate(newDate);
      form.remove();
    } catch (error) { status.textContent = error.message; }
    finally { date.disabled = false; button.disabled = !canSave || checked !== date.value; }
  };
  return fold;
}

// Moves the action the server recommends to the top of "What you can do", under a "Suggested next step" label,
// and puts a quiet "Other things you can do" label over the rest. With no recommendation nothing moves.
export function promoteAction(fold, why, heading) {
  if (!fold || !heading) return;
  let anchor = heading;
  if (anchor.nextElementSibling?.classList.contains("action-help")) anchor = anchor.nextElementSibling;
  const box = document.createElement("div");
  box.className = "recommended-action";
  textNode("p", "Suggested next step", box, "recommended-label");
  if (why) textNode("p", why, box, "action-help");
  anchor.after(box);
  box.append(fold);
  if (box.nextElementSibling?.classList.contains("schedule-action")) {
    const rest = document.createElement("p");
    rest.className = "other-actions-label";
    rest.textContent = "Other things you can do";
    box.after(rest);
  }
}

export function dateCheckForm(detail, item, panel, call, identity, requestId) {
  const options = detail.date_check;
  if (!options || !item) return;
  if (options.state) {
    textNode("p", "Date check " + options.state + " · " + options.owner, panel);
    return;
  }
  if (!options.recipients?.length) return;
  const {form, status} = formUnder("Prefer a task in Ondatrace instead?", panel,
    "Gives a teammate a task in Ondatrace to check the date, with no email or chat message.");
  const owner = field(form, "Who should verify this date?", "select");
  textNode("option", "Choose an owner", owner).value = "";
  for (const person of options.recipients) textNode("option", person.label, owner).value = person.id;
  const question = field(form, "Question shared with the recipient", "textarea");
  question.maxLength = 2000;
  question.value = (detail.why ? detail.why + "\n\n" : "") + "Which date does the source show today?";
  const due = field(form, "Follow up on (UTC)", "input", "date");
  due.value = new Date(Date.now() + 86400000).toISOString().slice(0, 10);
  const submit = textNode("button", "Assign in Ondatrace", form);
  let retryId = requestId();
  form.oninput = () => { retryId = requestId(); };
  submit.type = "button";
  submit.onclick = async event => {
    event.preventDefault();
    if (submit.disabled || !form.reportValidity()) return;
    const controls = Array.from(form.elements);
    controls.forEach(control => control.disabled = true);
    try {
      const receipt = await call("request_date_check", {...identity, finding_id:item.item_id,
        recipient_id:owner.value, question:question.value, review_on:due.value, request_id:retryId});
      if (!form.isConnected) return;
      if (receipt.organization_id !== identity.expected_org_id || receipt.viewer_user_id !== identity.expected_user_id ||
          receipt.finding_id !== item.item_id || receipt.recipient_id !== owner.value || receipt.request_id !== retryId ||
          !receipt.review_id) throw new Error("Refresh the finding to check whether the request was assigned.");
      status.textContent = "Date check assigned to " + owner.selectedOptions[0].textContent + " in Ondatrace.";
      form.remove();
    } catch (error) { status.textContent = error.message; }
    finally { controls.forEach(control => control.disabled = false); }
  };
}
