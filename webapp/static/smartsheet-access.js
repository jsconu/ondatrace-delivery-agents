const section=document.querySelector("[data-smartsheet-access]");
if (section) {
  const check=section.querySelector("button");
  const results=section.querySelector("[data-access-results]");
  check.onclick=async()=>{
    check.disabled=true;
    results.textContent="Checking your access…";
    try {
      const response=await fetch(section.dataset.smartsheetAccess,{credentials:"same-origin"});
      if (!response.ok) throw new Error("We could not check this finding's source access.");
      const data=await response.json();
      const {renderPlanAccess}=await import("./source-access.js");
      renderPlanAccess(data,results,{
        openPlan:url=>window.open(url,"_blank","noopener,noreferrer"),
        requestUpdate:(plan,editor)=>{
          const details=document.querySelector(".finding-message");
          if (!details) return;
          details.open=true;
          const form=details.querySelector("form");
          if (form) {
            const select=form.querySelector('[name="connection_id"]');
            const personal=Array.from(select.options).find(option=>option.dataset.transport!=="slack");
            if (personal) { select.value=personal.value; select.dispatchEvent(new Event("change",{bubbles:true})); }
            form.querySelector('[name="destination"]').value=editor.email;
            form.querySelector('[name="subject"]').value=("Quick check: "+plan.name).slice(0,200);
            const body=form.querySelector('[name="body"]');
            body.value="Hi "+editor.name+",\n\nCould you take a look at "+plan.name+" when you have a chance? If the dates need updating, would you mind making the change and confirming which date we should use?\n\nThanks!";
            body.focus();
          }
          details.scrollIntoView({block:"nearest",behavior:"smooth"});
        }
      });
    } catch(error) { results.textContent=error.message; }
    finally {check.disabled=false;}
  };
}
