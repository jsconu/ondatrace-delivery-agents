import { textNode } from "./ui.js";

export function meetingForm(detail, item, panel, call, identity, requestId, canSchedule, openLink) {
  const invitationState = {
    accepted:"Invitation accepted by Zoom", requested:"Email invitation requested from Webex",
    refused:"Invitation refused — check this Zoom contact", pending:"Invitation pending",
    sending:"Invitation status unconfirmed", uncertain:"Invitation unconfirmed — check before sending again"
  };
  const section = textNode("section", "", panel, "schedule-action");
  for (const previous of detail.recent_meetings || []) {
    textNode("p", previous.title + " · " + previous.status + " · " + new Date(previous.start_at).toLocaleString(), section);
    if (previous.join_url) textNode("p", previous.join_url, section);
  }
  const open = textNode("button", "Create in Zoom / Webex ▸", section);
  open.type = "button";
  open.setAttribute("aria-expanded", "false");
  const form = textNode("form", "", section);
  textNode("p", "Creates the meeting on your Zoom or Webex account. Invitations are sent only after you press Schedule and invite.", form, "action-help");
  form.hidden = true;
  open.onclick = () => { form.hidden = !form.hidden; open.setAttribute("aria-expanded", String(!form.hidden)); open.textContent = form.hidden ? "Create in Zoom / Webex ▸" : "Create in Zoom / Webex ▾"; };
  const field = (label, tag) => textNode(tag, "", textNode("label", label, form));
  const accounts = (detail.message_accounts || []).filter(a => ["zoom","webex"].includes(a.transport));
  if (!accounts.length) {
    textNode("p", "No Zoom or Webex host account is connected here. Ask your own Claude to create the meeting from its connector, or use Set up a meeting to open your calendar.", form);
    return;
  }
  const account = field("Meeting host account", "select");
  for (const a of accounts) textNode("option", a.label, account).value = a.id;
  const title = field("Meeting title", "input");
  title.value = (detail.calendar_invite?.title || detail.headline).slice(0, 200);
  title.maxLength = 200;
  title.required = true;
  const agenda = field("Agenda", "textarea");
  agenda.value = (detail.calendar_invite?.purpose || detail.why || "").slice(0, 4000);
  agenda.maxLength = 4000;
  const start = field("Start time (" + Intl.DateTimeFormat().resolvedOptions().timeZone + ")", "input");
  start.type = "datetime-local";
  start.required = true;
  const duration = field("Duration in minutes", "input");
  duration.type = "number"; duration.min = "5"; duration.max = "480"; duration.value = "30"; duration.required = true;
  const invitees = field("Invitee email addresses, separated by commas", "textarea");
  invitees.required = true;
  invitees.value = (detail.calendar_invite?.invitees || []).join(", ");
  const delivery = textNode("p", "", form);
  const explain = () => { delivery.textContent = accounts.find(a=>a.id===account.value).transport === "zoom" ?
    "Zoom sends the meeting link as a Team Chat message to each contact you name." :
    "Webex requests email invitations for the people you name."; };
  account.onchange = explain; explain();
  const submit = textNode("button", "Schedule and invite", form, "primary");
  submit.type = "button"; submit.disabled = !canSchedule;
  const status = textNode("p", "", section); status.setAttribute("role", "status");
  if (!canSchedule) textNode("p", "Scheduling needs an assigned project Manager with Decide permission in the enabled pilot.", form);
  const id = requestId();
  submit.onclick = async () => {
    if (submit.disabled || !form.reportValidity()) return;
    const controls = Array.from(form.elements);
    const payload = {...identity,finding_id:item.item_id,connection_id:account.value,title:title.value,agenda:agenda.value,
      start_at:new Date(start.value).toISOString(),duration:Number(duration.value),invitees:invitees.value,request_id:id};
    controls.forEach(c=>c.disabled=true);
    status.textContent = "Scheduling…";
    try {
      const result = await call("schedule_followup_meeting",payload);
      if (!form.isConnected) return;
      if (result.organization_id !== identity.expected_org_id || result.viewer_user_id !== identity.expected_user_id ||
          result.request_id !== id) throw new Error("Refresh before scheduling again.");
      if (["scheduled","partial"].includes(result.status) && result.join_url) {
        status.textContent = result.status === "partial" ? "Meeting scheduled. Some invitations need attention." : "Meeting scheduled.";
        const link = new URL(result.join_url);
        if (link.protocol === "https:" && (link.hostname.endsWith(".zoom.us") || link.hostname.endsWith(".webex.com") ||
            ["zoom.us","webex.com"].includes(link.hostname))) {
          textNode("p", result.join_url, section, "meeting-link");
          const join = textNode("button", "Open meeting", section);
          join.type = "button";
          join.onclick = async () => {
            try { await openLink(link.href); }
            catch { status.textContent = "Copy the meeting link above to open it."; }
          };
        }
        for (const [email,state] of Object.entries(result.invitations || {})) textNode("p", email + " · " + (invitationState[state] || "Check invitation status"), section);
      } else {
        status.textContent = result.status === "failed" ? "The provider refused this meeting. Check the host account and its scheduling permission." :
          "Scheduling is unconfirmed. Check your host account before trying again.";
      }
      form.remove();
    } catch(error) { status.textContent = error.message + " Check your host account before trying again."; }
  };
}
