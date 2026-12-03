import { textNode } from "./ui.js";

const inBox = box => box.value.split(/[,;\s]+/).map(e => e.trim().toLowerCase()).filter(Boolean);

// Search the people Ondatrace knows and add them to the invite, so nobody has to go and look up an address.
export function peoplePicker(everyone, box, form, single = false) {
  if (!everyone.length) {
    if (!single) textNode("p", "Ondatrace doesn't know anyone to suggest yet. Type the addresses above.", form, "action-help");
    return;
  }
  const search = textNode("input", "", textNode("label", single ? "Find someone" : "Add someone", form));
  search.type = "search";
  search.placeholder = "Search by name or email";
  search.autocomplete = "off";
  const list = textNode("div", "", form, "people-list");
  const draw = () => {
    const term = search.value.trim().toLowerCase(), chosen = new Set(inBox(box));
    const matches = everyone.filter(p => !chosen.has(p.email) && (p.email.includes(term) || (p.name || "").toLowerCase().includes(term))).slice(0, 6);
    list.replaceChildren();
    if (!matches.length) textNode("p", term ? "No one found. You can type the address in the box above." : "Everyone Ondatrace knows is already on the invite.", list, "action-help");
    for (const person of matches) {
      const add = textNode("button", "", list, "person-option");
      add.type = "button";
      textNode("span", person.name || person.email, add, "person-name");
      textNode("span", (person.name ? person.email + " · " : "") + person.source, add, "person-detail");
      add.onclick = () => {
        box.value = single ? person.email : [...inBox(box), person.email].join(", ");
        search.value = "";
        box.dispatchEvent(new Event("input", {bubbles:true}));
      };
    }
  };
  search.oninput = draw;
  box.addEventListener("input", draw);
  draw();
}

// Ondatrace fills in who and why. The person checks availability and sends it from their own calendar.
export function calendarForm(detail, item, panel, call, identity, openLink) {
  const plan = detail.calendar_invite;
  if (!plan || !item) return panel;
  const section = textNode("section", "", panel, "schedule-action");
  const open = textNode("button", "Set up a meeting", section);
  open.type = "button";
  open.setAttribute("aria-expanded", "false");
  const form = textNode("form", "", section);
  textNode("p", "Check people and availability in your calendar before sending an invitation.", form, "action-help");
  form.hidden = true;
  open.onclick = () => { form.hidden = !form.hidden; open.setAttribute("aria-expanded", String(!form.hidden)); };
  const field = (label, tag) => textNode(tag, "", textNode("label", label, form));
  const title = field("Meeting title", "input");
  title.value = plan.title;
  title.maxLength = 200;
  title.required = true;
  const people = field("Who to invite (email addresses, separated by commas)", "textarea");
  people.value = (plan.invitees || []).join(", ");
  peoplePicker(plan.people || [], people, form);
  const purpose = field("What the invite says", "textarea");
  purpose.value = plan.purpose;
  purpose.maxLength = 1500;
  const row = textNode("div", "", form, "calendar-buttons");
  const status = textNode("p", "", form);
  status.setAttribute("role", "status");
  for (const calendar of plan.calendars || []) {
    const button = textNode("button", calendar.label, row, "primary");
    button.type = "button";
    button.onclick = async () => {
      if (!form.reportValidity()) return;
      button.disabled = true;
      status.textContent = "Opening your calendar…";
      try {
        const result = await call("calendar_invite_link", {...identity, finding_id:item.item_id, provider:calendar.provider,
          title:title.value, purpose:purpose.value, invitees:people.value});
        if (!form.isConnected) return;
        if (result.organization_id !== identity.expected_org_id || result.viewer_user_id !== identity.expected_user_id ||
            result.provider !== calendar.provider) throw new Error("Refresh before opening your calendar.");
        const link = new URL(result.url);
        if (link.protocol !== "https:" || !["outlook.office.com","outlook.live.com","calendar.google.com"].includes(link.hostname))
          throw new Error("Refresh before opening your calendar.");
        await openLink(link.href);
        status.textContent = "Your calendar should now show a new event. Check that everyone is listed, find a time that works and send it from there. Ondatrace hasn't sent anything." +
          (result.invitees.length ? " If people are missing, paste the list above." : "");
      } catch (error) { status.textContent = error.message; }
      finally { button.disabled = false; }
    };
  }
  return form;
}
