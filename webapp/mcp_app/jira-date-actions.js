import { textNode } from "./ui.js";
import { messageForm } from "./message-actions.js";

export function jiraDateActions(detail, item, panel, call, identity, requestId, canDecide, openLink) {
  const check = detail.jira_date_check;
  const section = textNode("section", "", panel, "schedule-action");
  const status = textNode("p", check.status, section);
  status.setAttribute("role", "status");
  textNode("p", check.ticket + " last showed " + check.jira_date +
    " in Jira. The approved date for this task is " + check.approved_date + ".", section);
  if (check.last_read) textNode("p","Last imported " + new Date(check.last_read).toLocaleString(),section,"muted");
  if (check.reply_note) textNode("p",check.reply_note,section);
  if (check.assignee) textNode("p", "Jira assignee: " + check.assignee, section);
  if (check.url) {
    const ticket = textNode("button", "Open " + check.ticket + " in Jira", section);
    ticket.type = "button";
    ticket.onclick = () => openLink(check.url);
  }
  if (!["open","acknowledged"].includes(detail.status)) return;
  messageForm(detail,item,section,call,identity,requestId,canDecide,{
    label:"Ask for a date check",to:check.assignee_email,subject:check.subject,body:check.body,jiraComparison:check.comparison,
    help:"Review the recipient and both dates before sending.",
    onAccepted:() => { status.textContent = "Waiting for a reply"; }
  });
  if (!canDecide || !detail.can_record_jira_reply) return;
  const fold = textNode("details","",section);
  textNode("summary","Record a reply",fold);
  const form = textNode("form","",fold);
  const outcome = textNode("select","",textNode("label","What was confirmed?",form));
  outcome.required = true;
  for (const [value,label] of [["","Choose an outcome"],["approved",check.approved_date + " · Jira needs updating"],
    ["jira",check.jira_date + " · review the approved plan"],["explained","Both dates are intentional · close this finding"]]) {
    textNode("option",label,outcome).value = value;
  }
  const reason = textNode("textarea","",textNode("label","Who confirmed it, or why do the dates differ?",form));
  reason.required = true;
  reason.maxLength = 1000;
  const save = textNode("button","Save reply",form);
  save.type = "button";
  let id = requestId();
  form.oninput = () => { id = requestId(); };
  save.onclick = async event => {
    event.preventDefault();
    if (save.disabled || !form.reportValidity()) return;
    save.disabled = outcome.disabled = reason.disabled = true;
    try {
      const reply = await call("record_jira_date_reply",{...identity,finding_id:item.item_id,comparison:check.comparison,
        outcome:outcome.value,reason:reason.value,request_id:id});
      if (!form.isConnected) return;
      if (reply.organization_id !== identity.expected_org_id || reply.viewer_user_id !== identity.expected_user_id ||
          reply.finding_id !== item.item_id || reply.request_id !== id || reply.outcome !== outcome.value)
        throw new Error("Reopen the finding to verify the saved reply.");
      status.textContent = {approved:check.approved_date+" confirmed · Jira update pending",
        jira:check.jira_date+" confirmed · plan review pending",explained:"Difference explained · finding closed"}[reply.outcome];
      if (reply.outcome === "explained") section.replaceChildren(status);
      else { textNode("p",reason.value,section); fold.remove(); }
    } catch(error) {
      status.textContent = error.message;
      save.disabled = outcome.disabled = reason.disabled = false;
    }
  };
}
