import { providerIcon } from "./provider-icons.js";

let nextPicker = 0;

export function enhanceProviderSelect(select, label) {
  const root = document.createElement("div");
  root.className = "provider-picker";
  const trigger = document.createElement("button");
  trigger.type = "button";
  trigger.className = "provider-picker-trigger";
  trigger.setAttribute("role", "combobox");
  trigger.setAttribute("aria-label", label);
  trigger.setAttribute("aria-haspopup", "listbox");
  trigger.setAttribute("aria-expanded", "false");
  const menu = document.createElement("ul");
  menu.id = "provider-options-" + (++nextPicker);
  menu.className = "provider-picker-menu";
  menu.setAttribute("role", "listbox");
  menu.setAttribute("aria-label", label);
  menu.hidden = true;
  trigger.setAttribute("aria-controls", menu.id);
  root.append(trigger, menu);
  select.after(root);
  select.hidden = true;
  select.required = false;
  select.setAttribute("aria-hidden", "true");
  select.tabIndex = -1;
  let active = 0;
  let search = "";
  let lastKey = 0;

  const content = (option, parent) => {
    if (option.dataset.provider) {
      const badge = document.createElement("span");
      badge.className = "provider-icon-badge";
      badge.append(providerIcon(option.dataset.provider));
      parent.append(badge);
    }
    const name = document.createElement("span");
    name.className = "provider-picker-label";
    name.textContent = option.textContent;
    parent.append(name);
  };
  const outside = event => { if (!root.contains(event.target)) close(false); };
  const close = focus => {
    menu.hidden = true;
    trigger.setAttribute("aria-expanded", "false");
    document.removeEventListener("pointerdown", outside, true);
    if (focus) trigger.focus();
  };
  const sync = () => {
    trigger.replaceChildren();
    const option = select.selectedOptions[0] || select.options[0];
    if (option) content(option, trigger);
    const caret = document.createElement("span");
    caret.className = "provider-picker-caret";
    caret.textContent = "▾";
    caret.setAttribute("aria-hidden", "true");
    trigger.append(caret);
    trigger.disabled = select.disabled || select.options.length < 2;
    if (trigger.disabled) close(false);
    for (const [index, node] of Array.from(menu.children).entries()) {
      node.setAttribute("aria-selected", String(index === select.selectedIndex));
    }
  };
  const choose = index => {
    if (select.disabled || select.options[index].disabled) return;
    select.selectedIndex = index;
    select.dispatchEvent(new Event("input", {bubbles:true}));
    select.dispatchEvent(new Event("change", {bubbles:true}));
    sync();
    close(true);
  };
  const focusOption = index => {
    active = (index + menu.children.length) % menu.children.length;
    menu.children[active]?.focus();
  };
  const open = last => {
    if (trigger.disabled) return;
    menu.replaceChildren();
    for (const [index, option] of Array.from(select.options).entries()) {
      const row = document.createElement("li");
      row.className = "provider-picker-option";
      row.setAttribute("role", "option");
      row.setAttribute("aria-selected", String(option.selected));
      row.tabIndex = -1;
      content(option, row);
      row.onclick = event => { event.preventDefault(); choose(index); };
      row.onfocus = () => { active = index; };
      menu.append(row);
    }
    menu.hidden = false;
    trigger.setAttribute("aria-expanded", "true");
    document.addEventListener("pointerdown", outside, true);
    focusOption(last ? menu.children.length - 1 : Math.max(0, select.selectedIndex));
  };
  trigger.onclick = () => menu.hidden ? open(false) : close(false);
  trigger.onkeydown = event => {
    if (["ArrowDown","ArrowUp"].includes(event.key)) {
      event.preventDefault();
      open(event.key === "ArrowUp");
    } else if (event.key === "Escape") close(true);
  };
  menu.onkeydown = event => {
    const moves = {ArrowDown:active+1,ArrowUp:active-1,Home:0,End:menu.children.length-1};
    if (event.key in moves) {
      event.preventDefault();
      focusOption(moves[event.key]);
    } else if (["Enter"," "].includes(event.key)) {
      event.preventDefault();
      choose(active);
    } else if (event.key === "Escape") {
      event.preventDefault();
      close(true);
    } else if (event.key === "Tab") {
      close(true);
    } else if (event.key.length === 1) {
      const now = Date.now();
      search = now - lastKey > 700 ? event.key.toLowerCase() : search + event.key.toLowerCase();
      lastKey = now;
      const match = Array.from(select.options).findIndex(option=>option.textContent.toLowerCase().startsWith(search));
      if (match >= 0) focusOption(match);
    }
  };
  root.addEventListener("focusout", () => {
    setTimeout(() => { if (!root.contains(document.activeElement)) close(false); }, 0);
  });
  select.addEventListener("change", sync);
  new MutationObserver(sync).observe(select, {attributes:true,attributeFilter:["disabled"]});
  sync();
  return root;
}

for (const select of document.querySelectorAll("select[data-provider-picker]")) {
  enhanceProviderSelect(select, "Send using");
  const form = select.closest("form[data-followup-message]");
  const recipient = form?.querySelector("[data-message-recipient]");
  const destination = recipient?.querySelector("input[name=destination]");
  if (destination) {
    const syncRecipient = () => {
      const option = select.selectedOptions[0];
      const needsRecipient = !!option?.value && ["outlook", "zoom", "webex"].includes(option.dataset.transport);
      recipient.hidden = !needsRecipient;
      destination.disabled = !needsRecipient;
      destination.required = needsRecipient;
    };
    select.addEventListener("change", syncRecipient);
    syncRecipient();
  }
}
