import { enhanceProviderSelect } from "../static/provider-picker.js";
import { textNode } from "./ui.js";
import { peoplePicker } from "./calendar-actions.js";

// What each sending account does. Zoom and Webex send a direct message as the person, by email address.
const TRANSPORTS = {
  outlook: {button: "Send email", subject: true, to: true, limit: 12000},
  slack: {button: "Send to Slack", subject: false, to: false, limit: 12000},
  zoom: {button: "Send in Zoom", subject: false, to: true, limit: 1024,
    note: "The recipient must be one of your Zoom contacts."},
  webex: {button: "Send in Webex", subject: false, to: true, limit: 7000},
};

export function messageForm(detail, item, panel, call, identity, requestId, canSend, draft = null) {
  const section = textNode("section", "", panel, "schedule-action");
  for (const sent of detail.recent_messages || []) {
    const status = sent.status === "accepted" ? "Message accepted by the provider" :
      sent.status === "draft" ? "Message draft saved" : "Delivery unconfirmed — check before sending again";
    textNode("p", status + " · " + sent.destination, section);
  }
  const open = textNode("button", draft?.label || "Draft a follow-up message", section);
  open.type = "button";
  const form = textNode("form", "", section);
  textNode("p", draft?.help || "Check the recipient and message before you press Send. Nothing sends automatically.", form, "action-help");
  form.hidden = !draft?.open;
  open.setAttribute("aria-expanded", String(!form.hidden));
  open.onclick = () => { form.hidden = !form.hidden; open.setAttribute("aria-expanded", String(!form.hidden)); };
  const field = (title, tag) => textNode(tag, "", textNode("label", title, form));
  const accounts = detail.message_accounts || [];
  const account = field("Send using", "select");
  textNode("option", "Choose a sending account", account).value = "";
  for (const row of accounts) {
    const option = textNode("option", row.label, account);
    option.value = row.id;
    option.dataset.provider = row.transport;
  }
  account.required = true;
  if (accounts.length === 1 && (!draft?.to || accounts[0].transport !== "slack")) account.value = accounts[0].id;
  const to = field("Recipient email address", "input");
  to.type = "email";
  to.value = draft?.to || "";
  const finder = textNode("div", "", form, "people-finder");
  peoplePicker(detail.calendar_invite?.people || [], to, finder, true);
  const subject = field("Subject", "input");
  subject.value = draft?.subject || detail.message_draft?.subject || ("Quick question: " + detail.headline).slice(0, 200);
  subject.maxLength = 200;
  const body = field("Message", "textarea");
  body.value = draft?.body || detail.message_draft?.body || "Hi, could you help me confirm the latest date? If anything has changed, please let me know so we can update the plan. Thanks!";
  body.maxLength = 12000;
  body.required = true;
  const sender = textNode("p", "", form);
  const send = textNode("button", "Send message", form, "primary");
  send.type = "button";
  const status = textNode("p", "", section);
  status.setAttribute("role", "status");
  let id = requestId();
  let busy = false;
  const selectAccount = () => {
    const selected = accounts.find(a => a.id === account.value);
    const kind = TRANSPORTS[selected?.transport] || TRANSPORTS.outlook;
    to.parentElement.hidden = finder.hidden = !kind.to;
    to.required = Boolean(selected) && kind.to;
    subject.parentElement.hidden = !kind.subject;
    body.maxLength = kind.limit;
    send.textContent = selected ? kind.button : "Send message";
    sender.textContent = selected?.transport === "slack" ? "Posts as the Ondatrace Slack app to " + selected.label :
      selected ? "Sends from " + selected.label + (kind.note ? ". " + kind.note : "") : "";
    send.disabled = !canSend || !selected;
  };
  form.oninput = () => { if (!busy) { id = requestId(); status.textContent = ""; } };
  account.onchange = selectAccount;
  selectAccount();
  enhanceProviderSelect(account,"Send using");
  send.onclick = async () => {
    if (busy || send.disabled || !form.reportValidity()) return;
    const selected = accounts.find(a => a.id === account.value);
    const payload = {...identity, finding_id:item.item_id, connection_id:selected.id, transport:selected.transport,
      destination:to.value, subject:subject.value, body:body.value, request_id:id, ...(draft?.jiraComparison ? {jira_comparison:draft.jiraComparison} : {})};
    const controls = Array.from(form.elements);
    busy = true;
    controls.forEach(control => control.disabled = true);
    const onAccepted = draft?.onAccepted;
    let dispatchStarted = false;
    status.textContent = "Sending…";
    try {
      const draft = await call("prepare_followup_message", payload);
      if (!form.isConnected) return;
      if (draft.organization_id !== identity.expected_org_id || draft.viewer_user_id !== identity.expected_user_id ||
          draft.draft_id !== id || draft.body !== payload.body || draft.subject !== payload.subject ||
          draft.transport !== selected.transport ||
          (selected.transport !== "slack" && draft.destination !== payload.destination)) {
        throw new Error("Refresh before sending this message.");
      }
      dispatchStarted = true;
      const receipt = await call("send_followup_message", {...identity,draft_id:draft.draft_id});
      if (!form.isConnected) return;
      if (receipt.draft_id !== draft.draft_id || receipt.organization_id !== identity.expected_org_id ||
          receipt.viewer_user_id !== identity.expected_user_id || receipt.destination !== draft.destination ||
          receipt.transport !== draft.transport) throw new Error("Refresh to check this message's delivery.");
      status.textContent = receipt.status === "accepted" ? (payload.jira_comparison ? "Date check sent to " : "The provider accepted your message to ") + receipt.destination + "." :
        "Delivery is unconfirmed. Check the recipient or channel before sending another message.";
      if (receipt.status === "accepted") onAccepted?.();
      form.remove();
    } catch (error) {
      status.textContent = error.message + (dispatchStarted ? " Reopen the finding to check delivery before retrying." : "");
      if (!dispatchStarted) {
        busy = false;
        controls.forEach(control => control.disabled = false);
        selectAccount();
      }
    }
  };
  if (!accounts.length) textNode("p", "Nothing sends from here. Ask your own Claude to draft this message and send it from your own email or Slack once you approve it.", form);
  else if (!canSend) textNode("p", "Your connection needs Decide permission and your organization must enable sending.", form);
  return form;
}
