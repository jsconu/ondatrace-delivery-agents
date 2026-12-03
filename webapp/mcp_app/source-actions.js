import { textNode } from "./ui.js";
import { renderPlanAccess } from "../static/source-access.js";
import { messageForm } from "./message-actions.js";

export function sourceAccessForm(detail, item, panel, call, identity, requestId, canSend, openLink) {
  if (!detail.has_smartsheet_evidence || !item) return;
  const section = textNode("section", "", panel, "schedule-action");
  const check = textNode("button", "Check Smartsheet access", section);
  check.type = "button";
  const results = textNode("div", "", section);
  check.onclick = async () => {
    check.disabled = true;
    results.replaceChildren();
    textNode("p", "Checking your access…", results);
    try {
      const result = await call("get_smartsheet_permissions", {...identity, finding_id:item.item_id});
      if (!section.isConnected) return;
      if (result.organization_id !== identity.expected_org_id || result.viewer_user_id !== identity.expected_user_id ||
          result.finding_id !== item.item_id) throw new Error("Refresh before checking access for this finding.");
      renderPlanAccess(result, results, {
        openPlan:openLink,
        requestUpdate: (plan, editor) => {
          const draftPanel = textNode("div", "", section, "source-update-draft");
          messageForm(detail,item,draftPanel,call,identity,requestId,canSend,{
            to:editor.email, subject:("Quick check: "+plan.name).slice(0,200),
            body:"Hi "+editor.name+",\n\nCould you take a look at "+plan.name+
              " when you have a chance? If the dates need updating, would you mind making the change and confirming which date we should use?\n\nThanks!", open:true
          });
        }
      });
    } catch(error) {
      if (section.isConnected) { results.replaceChildren(); textNode("p",error.message,results); }
    } finally {check.disabled = false;}
  };
}
