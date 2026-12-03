function text(tag, value, parent) {
  const node = document.createElement(tag);
  node.textContent = value;
  parent.append(node);
  return node;
}

const roles = {OWNER:"Owner", ADMIN:"Admin", EDITOR:"Editor", EDITOR_SHARE:"Editor"};
export function renderPlanAccess(result, parent, actions) {
  parent.replaceChildren();
  if (!Array.isArray(result.plans) || !result.plans.length) {
    text("p","There is no readable Smartsheet evidence to check for this finding.",parent);
    return;
  }
  for (const plan of result.plans) {
    const section = text("section","",parent);
    text("h3",plan.name,section);
    text("p",plan.note,section);
    if (plan.checked_at) text("p","Checked "+new Date(plan.checked_at).toLocaleString(),section).className="muted";
    if (plan.editors?.length) {
      text("p","Known people with edit access",section);
      const label = text("label","Ask for an update",section);
      const select = text("select","",label);
      for (const [index,editor] of plan.editors.entries()) {
        text("option",editor.name+" · "+(roles[editor.access_level] || "Editor"),select).value=String(index);
      }
      const request = text("button","Request an update",section);
      request.type="button";
      request.onclick=()=>actions.requestUpdate(plan,plan.editors[Number(select.value)]);
    } else {
      text("p","We couldn't confirm who can edit this plan.",section);
    }
    let trustedURL = null;
    try {
      const url = new URL(plan.web_url);
      if (url.protocol === "https:" && ["app.smartsheet.com","app.smartsheet.eu","app.smartsheet.au"].includes(url.hostname) && !url.username) trustedURL = url.href;
    } catch {}
    if (trustedURL) {
      const open = text("button","Open plan in Smartsheet",section);
      open.type="button";
      open.onclick=()=>actions.openPlan(trustedURL);
    }
  }
  if (result.more_plans) text("p","More Smartsheet sources are linked to this finding. Open Sources to check them.",parent);
}
