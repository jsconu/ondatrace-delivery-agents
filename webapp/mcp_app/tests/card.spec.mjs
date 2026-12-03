import { test, expect } from "@playwright/test";

test("shows pending analysis coverage without implying that silence is clean", async ({ page }) => {
  await page.goto("/");
  const card = page.frameLocator("iframe");
  await expect(card.locator("#analysis-status")).toContainText("when you ask your assistant");
  await expect(card.locator("#triage-status")).toContainText("5 new updates have not been read yet");
  await expect(card.locator("#triage-status")).toContainText("Some updates need a separate review");
  await expect(card.locator("#triage-status")).not.toContainText("chunks");
  await expect(card.locator("#triage-status")).toContainText("2 meeting transcripts waiting");
});

test("only an explicit click asks the host assistant to triage", async ({ page }) => {
  const card = await open(page);
  expect(await page.evaluate(() => window.requestedMessage)).toBeUndefined();
  await card.locator("#coverage-summary").click();
  await card.getByRole("button", { name: "Ask assistant to review 3 updates" }).click();
  await expect(card.locator("#notice")).toContainText("Review requested");
  const request = await page.evaluate(() => window.requestedMessage);
  expect(request.role).toBe("user");
  expect(request.content[0].text).toContain("expected_org_id 11111111-1111-4111-8111-111111111111");
  expect(request.content[0].text).toContain("source_kind inbox or meeting");
  expect(request.content[0].text).toContain("Fetch every chunk");
  expect(await page.evaluate(() => calls.some(c => c.name === "claim_triage_updates"))).toBe(false);
});

test("hosts without chat messaging leave the manual chat path available", async ({ page }) => {
  const card = await open(page, "nomessage");
  await expect(card.locator("#ask-triage")).toBeHidden();
  await expect(card.locator("#triage-status")).toContainText("Ask your assistant");
});

let pageErrors = [];
test.beforeEach(async ({ page }) => {
  pageErrors = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));
});
test.afterEach(() => expect(pageErrors).toEqual([]));

async function open(page, scenario = "normal") {
  await page.goto("/?scenario=" + scenario);
  const card = page.frameLocator("iframe");
  await expect(card.locator("#scope")).toContainText("Pilot PMO");
  return card;
}

test("reads evidence and shows current and proposed values without creating a case", async ({ page }) => {
  const card = await open(page);
  await card.getByRole("button", { name: "Review change" }).click();
  await expect(card.locator("#detail")).toContainText("Current value: May 1");
  await expect(card.locator("#detail")).toContainText("Proposed value: May 15");
  await expect(card.locator("#detail")).toContainText("<img src=x");
  await expect(card.locator("#detail img")).toHaveCount(0);
  expect(await page.evaluate(() => savedCases.length)).toBe(0);
});

test("retains the request identity after a saved case loses its response", async ({ page }) => {
  const card = await open(page, "lost-response");
  await card.getByRole("button", { name: "Help and support", exact: true }).click();
  await card.getByRole("button", { name: "Report an issue", exact: true }).click();
  await card.getByLabel("Summary", { exact: true }).fill("Report unavailable");
  await card.getByLabel("What happened?").fill("The report did not open.");
  await card.getByRole("button", { name: "File support case" }).click();
  await expect(card.getByRole("button", { name: "Retry saved submission" })).toBeEnabled();
  await expect(card.getByLabel("Summary", { exact: true })).toHaveAttribute("readonly", "");
  await card.getByRole("button", { name: "Retry saved submission" }).click();
  await expect(card.locator("#case-list")).toContainText("Report unavailable");
  expect(await page.evaluate(() => savedCases.length)).toBe(1);
  const writes = await page.evaluate(() => calls.filter(c => c.name === "create_support_case"));
  expect(writes).toHaveLength(2);
  expect(writes[0].args.request_id).toBe(writes[1].args.request_id);
});

test("readonly grants keep case creation disabled", async ({ page }) => {
  const card = await open(page, "readonly");
  await card.getByRole("button", { name: "Help and support", exact: true }).click();
  await card.getByRole("button", { name: "Report an issue", exact: true }).click();
  await expect(card.getByRole("button", { name: "File support case" })).toBeDisabled();
  await expect(card.locator("#case-scope-notice")).toContainText("allows reading");
  expect(await page.evaluate(() => calls.some(c => c.name === "create_support_case"))).toBe(false);
});

test("untrusted text is rendered as text and foreign-window messages are ignored", async ({ page }) => {
  const card = await open(page, "malicious");
  await expect(card.locator("#attention-list img")).toHaveCount(0);
  await expect(card.locator("#attention-list")).toContainText("<img src=x");
  const frame = page.frames().find(f => f.url().endsWith("/app"));
  await frame.evaluate(() => window.dispatchEvent(new MessageEvent("message", {
    source: window, data: {jsonrpc:"2.0",method:"ui/notifications/tool-result",params:{
      content:[{type:"text",text:JSON.stringify({workspace_version:1,organization_name:"Spoofed"})}]
    }}
  })));
  await expect(card.locator("#scope")).toContainText("Pilot PMO");
});

test("refreshing a changed organization clears an unsent draft", async ({ page }) => {
  const card = await open(page);
  await card.getByRole("button", { name: "Help and support", exact: true }).click();
  await card.getByRole("button", { name: "Report an issue", exact: true }).click();
  await card.getByLabel("Summary", { exact: true }).fill("Private draft");
  await page.evaluate(() => changeOrg());
  await refreshView(card);
  await expect(card.locator("#scope")).toContainText("Other PMO");
  await expect(card.getByLabel("Summary", { exact: true })).toHaveValue("");
  expect(await page.evaluate(() => savedCases.length)).toBe(0);
});

test("opens the pinned review and its PDF while live dates move on", async ({ page }) => {
  const card = await open(page);
  await page.evaluate(() => advanceLiveDate());
  await refreshView(card);
  await card.getByRole("button",{name:"Reviews",exact:true}).click();
  await listView(card, "reviews");
  await card.getByRole("button",{name:"Open saved revision"}).click();
  await expect(card.locator("#review-detail")).toContainText("Target 2027-05-15");
  await expect(card.locator("#review-detail")).toContainText("Priya");
  await expect(card.locator("#review-detail")).toContainText("Owner at review: Marcus");
  await card.getByRole("button",{name:"Download this revision as PDF"}).click();
  await expect.poll(()=>page.evaluate(()=>window.openedLink || "")).toContain("55555555-5555-4555-8555-555555555555/export.pdf");
  expect(await page.evaluate(()=>calls.some(c=>c.name.includes("publish")))).toBe(false);
});

test("lost preparation responses reuse one draft request and require web publication", async ({ page }) => {
  const card = await open(page,"review-lost-response");
  await card.getByRole("button",{name:"Reviews",exact:true}).click();
  await newReview(card);
  await card.getByLabel("Review title",{exact:true}).fill("Pilot weekly review");
  if (!(await card.getByRole("button",{name:"Create draft",exact:true}).isVisible())) await newReview(card);
  await card.getByRole("button",{name:"Create draft",exact:true}).click();
  await expect(card.getByRole("button",{name:"Retry draft request"})).toBeEnabled();
  await expect(card.getByLabel("Review title",{exact:true})).toHaveAttribute("readonly","");
  await card.getByRole("button",{name:"Retry draft request"}).click();
  await expect(card.locator("#review-detail")).toContainText("Pilot weekly review");
  await expect(card.getByRole("button",{name:"Review and publish in Ondatrace"})).toBeVisible();
  expect(await page.evaluate(()=>savedReviews.length)).toBe(2);
  const writes=await page.evaluate(()=>calls.filter(c=>c.name==="prepare_portfolio_review"));
  expect(writes).toHaveLength(2);
  expect(writes[0].args).toEqual(writes[1].args);
  expect(writes[0].args.expected_user_id).toBe("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa");
});

test("a saved draft followed by refresh failure is acknowledged as saved", async ({ page }) => {
  const card=await open(page,"review-refresh-error");
  await card.getByRole("button",{name:"Reviews",exact:true}).click();
  if (!(await card.getByRole("button",{name:"Create draft",exact:true}).isVisible())) await newReview(card);
  await card.getByRole("button",{name:"Create draft",exact:true}).click();
  await expect(card.locator("#notice")).toContainText("was saved. Refresh to open it.");
  await expect(card.getByRole("button",{name:"Retry draft request"})).toHaveCount(0);
  expect(await page.evaluate(()=>savedReviews.length)).toBe(2);
});

test("account changes in the same org clear draft text and saved detail", async ({ page }) => {
  const card=await open(page);
  await card.getByRole("button",{name:"Reviews",exact:true}).click();
  await listView(card, "reviews");
  await card.getByRole("button",{name:"Open saved revision"}).click();
  await expect(card.locator("#review-detail")).toContainText("Friday portfolio review");
  await newReview(card);
  await card.getByLabel("Review title",{exact:true}).fill("Private review draft");
  await card.getByRole("button",{name:"Help and support",exact:true}).click();
  await card.getByRole("button", { name: "Report an issue", exact: true }).click();
  await card.getByLabel("Summary",{exact:true}).fill("Private issue draft");
  await page.evaluate(()=>changeUser());
  await refreshView(card);
  await expect(card.getByLabel("Summary",{exact:true})).toHaveValue("");
  await card.getByRole("button",{name:"Reviews",exact:true}).click();
  await expect(card.getByLabel("Review title",{exact:true})).toHaveValue("Portfolio review");
  await expect(card.locator("#review-detail")).toBeEmpty();
});

test("an older review response cannot restore detail after an org change", async ({ page }) => {
  const card=await open(page,"review-slow");
  await card.getByRole("button",{name:"Reviews",exact:true}).click();
  await listView(card, "reviews");
  await card.getByRole("button",{name:"Open saved revision"}).click();
  await expect.poll(()=>page.evaluate(()=>typeof window.releaseReview)).toBe("function");
  await page.evaluate(()=>changeOrg());
  await refreshView(card);
  await expect(card.locator("#scope")).toContainText("Other PMO");
  await page.evaluate(()=>releaseReview());
  await expect(card.locator("#review-detail")).toBeEmpty();
  await expect(card.locator("#review-list")).not.toContainText("Friday portfolio review");
});

test("readonly grants open reviews while keeping preparation disabled", async ({ page }) => {
  const card=await open(page,"readonly");
  await card.getByRole("button",{name:"Reviews",exact:true}).click();
  await newReview(card);
  await expect(card.getByRole("button",{name:"Create draft",exact:true})).toBeDisabled();
  await listView(card, "reviews");
  await card.getByRole("button",{name:"Open saved revision"}).click();
  await expect(card.locator("#review-detail")).toContainText("Revision 1");
  expect(await page.evaluate(()=>calls.some(c=>c.name==="prepare_portfolio_review"))).toBe(false);
});

test("initial host theme is applied to the card", async ({ page }) => {
  const card=await open(page,"dark");
  await expect(card.locator("html")).toHaveAttribute("data-theme","dark");
  await expect(card.locator("body")).toHaveCSS("background-color","rgb(13, 22, 20)");
});

test("a paused export capability keeps saved links usable without offering a download", async ({ page }) => {
  const card=await open(page,"export-paused");
  await card.getByRole("button",{name:"Reviews",exact:true}).click();
  await listView(card, "reviews");
  await card.getByRole("button",{name:"Open saved revision"}).click();
  await expect(card.locator("#review-detail")).toContainText("Downloads are not enabled");
  await expect(card.getByRole("button",{name:"Download this revision as PDF"})).toHaveCount(0);
  await expect(card.getByRole("button",{name:"Open this saved revision in Ondatrace"})).toBeVisible();
});

test("saved review text stays inert and fits the mobile card", async ({ page }) => {
  await page.setViewportSize({width:360,height:1100});
  const card=await open(page,"review-malicious");
  await page.locator("iframe").evaluate(frame=>frame.style.width="100%");
  await card.getByRole("button",{name:"Reviews",exact:true}).click();
  await listView(card, "reviews");
  await card.getByRole("button",{name:"Open saved revision"}).click();
  await expect(card.locator("#review-detail")).toContainText("<img src=x");
  await expect(card.locator("#review-detail img")).toHaveCount(0);
  const frame=page.frames().find(f=>f.url().endsWith("/app"));
  expect(await frame.evaluate(()=>document.documentElement.scrollWidth<=document.documentElement.clientWidth)).toBe(true);
});

async function supportCase(page, scenario="case-normal") {
  const card=await open(page,scenario);
  await card.getByRole("button",{name:"Help and support",exact:true}).click();
  await listView(card, "support");
  await card.getByRole("button",{name:"Open conversation",exact:true}).first().click();
  await expect(card.locator("#case-detail")).toContainText("Report unavailable");
  return card;
}

test("pages a reporter's conversation without claiming email delivery",async({page})=>{
  const card=await supportCase(page);
  await expect(card.locator("#case-detail")).toContainText("Earlier detail 20");
  await expect(card.locator("#case-detail")).toContainText("does not confirm email delivery");
  await card.getByRole("button",{name:"Older messages",exact:true}).click();
  await expect(card.locator("#case-detail")).toContainText("Original report.");
  await expect(card.locator("#case-detail")).toContainText("A human checked the issue.");
  await card.getByRole("button",{name:"Newest messages",exact:true}).click();
  await expect(card.locator("#case-detail")).toContainText("Earlier detail 20");
  await card.getByRole("button",{name:"Open this case in Ondatrace",exact:true}).click();
  await expect.poll(()=>page.evaluate(()=>window.openedLink)).toContain("/support/cases/11111111-1111-4111-8111-111111111111/44444444-4444-4444-8444-444444444444");
});

test("lost detail responses reuse the same case request and frozen text",async({page})=>{
  const card=await supportCase(page,"case-lost-detail");
  await card.getByLabel("Additional details",{exact:true}).fill("The saved review still fails to open.");
  await card.getByRole("button",{name:"Send details",exact:true}).click();
  await expect(card.locator("#notice")).toContainText("Retry keeps the same");
  await expect(card.getByLabel("Additional details",{exact:true})).toHaveAttribute("readonly","");
  await card.getByRole("button",{name:"Retry saved detail",exact:true}).click();
  await expect(card.locator("#notice")).toContainText("Details saved on case");
  await expect(card.locator("#case-detail")).toContainText("The saved review still fails to open.");
  await expect(card.getByLabel("Additional details",{exact:true})).toHaveValue("");
  const writes=await page.evaluate(()=>calls.filter(c=>c.name==="add_support_case_detail"));
  expect(writes).toHaveLength(2);
  expect(writes[0].args).toEqual(writes[1].args);
  expect(writes[0].args.expected_user_id).toBe("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa");
  expect(writes[0].args.case_id).toBe("44444444-4444-4444-8444-444444444444");
  await expect(card.locator("#case-detail blockquote").filter({hasText:"The saved review still fails to open."})).toHaveCount(1);
});

test("saved details followed by a failed refresh stay acknowledged as saved",async({page})=>{
  const card=await supportCase(page,"case-detail-refresh-error");
  await card.getByLabel("Additional details",{exact:true}).fill("New diagnostic detail.");
  await card.getByRole("button",{name:"Send details",exact:true}).click();
  await expect(card.locator("#notice")).toContainText("Details saved as event");
  await expect(card.getByLabel("Additional details",{exact:true})).toHaveValue("");
  await expect(card.getByRole("button",{name:"Retry saved detail",exact:true})).toHaveCount(0);
  await card.getByRole("button",{name:"Reload conversation",exact:true}).click();
  await expect(card.locator("#case-detail")).toContainText("New diagnostic detail.");
  expect(await page.evaluate(()=>calls.filter(c=>c.name==="add_support_case_detail").length)).toBe(1);
});

test("drafts stay with their case and clear on account change",async({page})=>{
  const card=await supportCase(page);
  await card.getByLabel("Additional details",{exact:true}).fill("First case draft.");
  await listView(card, "support");
  await card.getByRole("button",{name:"Open conversation",exact:true}).nth(1).click();
  await expect(card.locator("#case-detail")).toContainText("Second issue");
  await expect(card.getByLabel("Additional details",{exact:true})).toHaveValue("");
  await card.getByLabel("Additional details",{exact:true}).fill("Second case draft.");
  await listView(card, "support");
  await card.getByRole("button",{name:"Open conversation",exact:true}).first().click();
  await expect(card.getByLabel("Additional details",{exact:true})).toHaveValue("First case draft.");
  await refreshView(card);
  await expect(card.getByLabel("Additional details",{exact:true})).toHaveValue("First case draft.");
  await page.evaluate(()=>window.changeUser());
  await refreshView(card);
  await expect(card.locator("#case-conversation")).toBeHidden();
  await expect(card.locator("#case-detail")).toBeEmpty();
  await expect(card.getByLabel("Additional details",{exact:true})).toHaveValue("");
});

test("an older case response cannot replace a newer selected conversation",async({page})=>{
  const card=await open(page,"case-slow-read");
  await card.getByRole("button",{name:"Help and support",exact:true}).click();
  await listView(card, "support");
  await card.getByRole("button",{name:"Open conversation",exact:true}).first().click();
  await expect.poll(()=>page.evaluate(()=>typeof window.releaseCaseRead)).toBe("function");
  await listView(card, "support");
  await card.getByRole("button",{name:"Open conversation",exact:true}).nth(1).click();
  await expect(card.locator("#case-detail")).toContainText("Second issue");
  await page.evaluate(()=>window.releaseCaseRead());
  await expect(card.locator("#case-detail")).not.toContainText("Report unavailable");
});

test("an account refresh hides a conversation and ignores an old saved-detail response",async({page})=>{
  const card=await supportCase(page,"case-slow-detail");
  await card.getByLabel("Additional details",{exact:true}).fill("Old account detail.");
  await card.getByRole("button",{name:"Send details",exact:true}).click();
  await expect.poll(()=>page.evaluate(()=>typeof window.releaseCaseDetail)).toBe("function");
  await page.evaluate(()=>window.changeOrg());
  await refreshView(card);
  await expect(card.locator("#scope")).toContainText("Other PMO");
  await page.evaluate(()=>window.releaseCaseDetail());
  await expect(card.locator("#case-conversation")).toBeHidden();
  await expect(card.locator("#case-detail")).toBeEmpty();
  await expect(card.locator("#notice")).not.toContainText("Details saved on case");
});

test("readonly grants can open conversations but cannot add details",async({page})=>{
  const card=await supportCase(page,"case-readonly");
  await expect(card.getByRole("button",{name:"Send details",exact:true})).toBeDisabled();
  await expect(card.getByLabel("Additional details",{exact:true})).toBeDisabled();
  await expect(card.locator("#case-reply-scope")).toContainText("allows reading");
  expect(await page.evaluate(()=>calls.some(c=>c.name==="add_support_case_detail"))).toBe(false);
});

test("case message text stays inert and wraps in the mobile card",async({page})=>{
  const card=await supportCase(page,"case-malicious");
  await expect(card.locator("#case-detail")).toContainText("<img src=x");
  await expect(card.locator("#case-detail img")).toHaveCount(0);
  await page.locator("iframe").evaluate(frame=>{frame.style.width="360px";frame.style.height="1500px";});
  const frame=page.frames().find(f=>f.url().endsWith("/app"));
  expect(await frame.evaluate(()=>document.documentElement.scrollWidth<=document.documentElement.clientWidth)).toBe(true);
});

for (const width of [1000, 360]) {
  test(`branded workspace navigation and offline fonts work at ${width}px`, async ({ page }) => {
    const external = [];
    page.on("request", request => { if (!request.url().startsWith("http://127.0.0.1:") && !request.url().startsWith("data:")) external.push(request.url()); });
    const card = await open(page);
    await page.locator("iframe").evaluate((frame, size) => { frame.style.width = size + "px"; }, width);
    const frame = page.frames().find(frame => frame.url().endsWith("/app"));
    await frame.evaluate(() => document.fonts.ready);
    expect(await frame.evaluate(() => ["Bricolage Grotesque", "IBM Plex Sans", "IBM Plex Mono"].every(family =>
      [...document.fonts].some(font => font.family.replaceAll('"', '') === family && (font.status === "loaded" || family === "IBM Plex Mono"))))).toBe(true);
    await expect(card.locator("#coverage-summary")).toHaveText("5 source updates not yet reviewed");
    await expect(card.getByRole("button", { name: "Today", exact: true })).toHaveAttribute("aria-current", "page");
    await card.getByRole("button", { name: "Reviews", exact: true }).click();
    await expect(card.locator("#page-title")).toHaveText("Portfolio reviews");
    await expect(card.locator("#attention")).toBeHidden();
    await expect(card.locator(".coverage")).toBeHidden();
    await expect(card.locator("#review-list")).toContainText("Friday portfolio review");
    await card.getByRole("button", { name: "Help and support", exact: true }).click();
    await expect(card.locator("#page-title")).toHaveText("Support");
    await expect(card.locator("#reviews")).toBeHidden();
    await expect(card.getByRole("button", { name: "Product help", exact: true })).toHaveCount(0);
    await expect(card.locator("#help-results")).toContainText("A project update is missing");
    await card.getByRole("button", { name: "Today", exact: true }).click();
    expect(await frame.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    expect(external).toEqual([]);
  });
}

async function listView(card, panel) {
  const back = card.locator(`[data-back="${panel}"]:visible`);
  if (await back.count()) await back.first().click();
}
async function newReview(card) {
  await listView(card, "reviews");
  await card.getByRole("button", {name:"New review",exact:true}).click();
}
async function refreshView(card) {
  const back = card.locator("[data-back]:visible");
  if (await back.count()) await back.first().click();
  await card.getByRole("button",{name:"Refresh saved information",exact:true}).click();
}

test("each section replaces the queue and its background status with one focused task", async ({page}) => {
  const card = await open(page);
  await card.getByRole("button", {name:"Review change",exact:true}).click();
  await expect(card.locator("#attention-list")).toBeHidden();
  await expect(card.locator(".coverage")).toBeHidden();
  await expect(card.getByRole("button", {name:"Review in Ondatrace",exact:true})).toBeVisible();
  await card.getByRole("button", {name:"Review in Ondatrace",exact:true}).click();
  await expect.poll(()=>page.evaluate(()=>window.openedLink || "")).toContain("/today/items/proposal/33333333-3333-4333-8333-333333333333");
  await card.getByRole("button",{name:"Reviews",exact:true}).click();
  await card.getByRole("button",{name:"Open saved revision",exact:true}).click();
  await expect(card.locator("#review-list")).toBeHidden();
  await expect(card.locator("#review-form")).toBeHidden();
  await expect(card.locator("#review-detail")).toBeVisible();
  await listView(card, "reviews");
  await expect(card.locator("#review-list")).toBeVisible();
  await card.getByRole("button",{name:"Help and support",exact:true}).click();
  await expect(card.locator("#case-form")).toBeHidden();
  await expect(card.locator(".coverage")).toBeHidden();
  await card.getByRole("button",{name:"Report an issue",exact:true}).click();
  await expect(card.locator("#case-form")).toBeVisible();
  await expect(card.locator("#case-list")).toBeHidden();
});

test("Today shows three server-prioritized items and expands saved items without a tool call", async ({page}) => {
  const card = await open(page, "many-items");
  await expect(card.locator("#attention-list article")).toHaveCount(3);
  const calls = await page.evaluate(()=>window.calls.length);
  await card.getByRole("button",{name:"Show 3 more",exact:true}).click();
  await expect(card.locator("#attention-list article")).toHaveCount(6);
  expect(await page.evaluate(()=>window.calls.length)).toBe(calls);
});

test("the first review action fits on the first mobile screen", async ({page}) => {
  const card = await open(page);
  await page.locator("iframe").evaluate(frame=>{frame.style.width="360px";frame.style.height="620px";});
  const frame = page.frames().find(f=>f.url().endsWith("/app"));
  const action = await card.getByRole("button", {name:"Review change",exact:true}).boundingBox();
  const outer = await page.locator("iframe").boundingBox();
  expect(action.y + action.height - outer.y).toBeLessThan(500);
  expect(await frame.evaluate(()=>document.documentElement.scrollWidth<=document.documentElement.clientWidth)).toBe(true);
});

test("a delayed read cannot take the user back to a section they left", async ({page}) => {
  const card = await open(page,"review-slow");
  await card.getByRole("button",{name:"Reviews",exact:true}).click();
  await card.getByRole("button",{name:"Open saved revision",exact:true}).click();
  await expect.poll(()=>page.evaluate(()=>typeof window.releaseReview)).toBe("function");
  await card.getByRole("button",{name:"Help and support",exact:true}).click();
  await page.evaluate(()=>window.releaseReview());
  await expect(card.locator("#page-title")).toHaveText("Support");
  await expect(card.locator("#support [data-view=list]")).toBeVisible();
  await expect(card.locator("#review-detail")).toBeEmpty();
});

test("a saved support reply does not reopen a conversation after Back", async ({page}) => {
  const card = await supportCase(page,"case-slow-detail");
  await card.getByLabel("Additional details",{exact:true}).fill("A short follow-up.");
  await card.getByRole("button",{name:"Send details",exact:true}).click();
  await expect.poll(()=>page.evaluate(()=>typeof window.releaseCaseDetail)).toBe("function");
  await listView(card,"support");
  await page.evaluate(()=>window.releaseCaseDetail());
  await expect(card.getByRole("button",{name:"Open conversation",exact:true}).first()).toBeEnabled();
  await expect(card.locator("#case-conversation")).toBeHidden();
  await expect(card.locator("#support [data-view=list]")).toBeVisible();
  await expect(card.locator("#page-title")).toHaveText("Support");
});

test("a late saved-review read cannot replace a new review form", async ({page}) => {
  const card = await open(page,"review-slow");
  await card.getByRole("button",{name:"Reviews",exact:true}).click();
  await card.getByRole("button",{name:"Open saved revision",exact:true}).click();
  await expect.poll(()=>page.evaluate(()=>typeof window.releaseReview)).toBe("function");
  await card.getByRole("button",{name:"New review",exact:true}).click();
  await page.evaluate(()=>window.releaseReview());
  await expect(card.locator("#review-form")).toBeVisible();
  await expect(card.locator("#review-detail")).toBeEmpty();
  await expect(card.locator("#page-title")).toHaveText("Prepare a review");
});

test("warns on Today when a source behind the findings is stale, with the detail folded away", async ({ page }) => {
  const card = await open(page, "stale-sources");
  await expect(card.locator(".source-warning")).toContainText("1 of 3 sources may be out of date");
  await expect(card.locator(".source-warning")).toHaveAttribute("role", "status");
  await expect(card.locator(".source-warning details")).not.toHaveAttribute("open", "");
  await card.locator(".source-warning summary").click();
  await expect(card.locator(".source-warning details")).toContainText("Jira — Vendor testing — Insufficient access");
  await expect(card.locator(".source-warning img")).toHaveCount(0);
  expect(await page.evaluate(() => window.hacked)).toBeUndefined();
});

test("shows no source warning when every source is current", async ({ page }) => {
  const card = await open(page);
  await expect(card.locator(".source-warning")).toHaveCount(0);
});

test("a pending date change lists the downstream projects it could squeeze, as plain text", async ({ page }) => {
  const card = await open(page);
  await card.getByRole("button", { name: "Review change" }).click();
  const impact = card.locator("#detail .downstream-impact");
  await expect(impact).toContainText("Other projects this could affect");
  await expect(impact).toContainText("Customer deployment");
  await expect(impact).toContainText("Target 2027-05-10 is 5 days before the proposed date.");
  await expect(impact).toContainText("Milestone “Readiness review” (2027-05-08) is 7 days before it.");
  await expect(impact).toContainText("and was already behind.");
  await expect(impact).toContainText("Linked through Vendor testing → Customer deployment → Training");
  await expect(impact).toContainText("compares dates only");
  await expect(impact.locator("img")).toHaveCount(0);
  expect(await page.evaluate(() => window.hacked)).toBeUndefined();
});

test("the source warning and downstream impact fit a 360px card without sideways scrolling", async ({ page }) => {
  const card = await open(page, "stale-sources");
  await page.locator("iframe").evaluate((frame) => { frame.style.width = "360px"; });
  const frame = page.frames().find(f => f.url().endsWith("/app"));
  await card.locator(".source-warning summary").click();
  expect(await frame.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  await card.getByRole("button", { name: "Review change" }).click();
  await expect(card.locator("#detail .downstream-impact")).toBeVisible();
  expect(await frame.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
});

test("an empty queue with no sources connected says so instead of looking blank", async ({ page }) => {
  const card = await open(page, "empty-queue");
  await expect(card.locator("#attention-list .source-warning")).toContainText("No sources are connected");
  await expect(card.locator("#attention-list")).toContainText("Nothing needs you right now");
});

test("reads answers wrapped the way a real host delivers them (structuredContent.result is a JSON string)", async ({ page }) => {
  const card = await open(page);
  // open() already waits for the organization name, which only appears once the wrapped answer is understood.
  await expect(card.locator("#scope")).toContainText("Pilot PMO");
  await expect(card.locator(".workspace-name")).toHaveText("Pilot PMO");
  await expect(card.locator("#attention-list")).toContainText("Testing date needs review");
});


async function projectView(page, scenario="normal") {
  const card = await open(page, scenario);
  await card.getByRole("button", {name:"Projects",exact:true}).click();
  await expect(card.locator("#project-list")).toContainText("Vendor testing");
  await card.getByRole("button",{name:"View project status",exact:true}).click();
  return card;
}

test("Projects shows saved milestones, visible counts, stale sources and evidence", async({page})=>{
  const card=await projectView(page);
  await expect(card.locator("#project-status")).toContainText("Validation gate");
  await expect(card.locator("#project-status")).toContainText("1 open risk · 0 open issues · 1 recorded decision");
  await expect(card.locator("#project-status")).toContainText("Saved status is more than 2 days old");
  await expect(card.locator("#project-status .source-warning")).toContainText(["Saved status", "Jira is out of date"]);
  await card.locator("#project-status").getByRole("button",{name:"View evidence",exact:true}).first().click();
  await expect(card.locator("#project-evidence")).toContainText("Source passage");
  await expect(card.locator("#project-status")).toBeHidden();
  await card.getByRole("button",{name:"← Back to project",exact:true}).click();
  await expect(card.locator("#project-status")).toContainText("decision recorded since your previous view");
  const reads=await page.evaluate(()=>calls.filter(c=>c.name==="get_project_status"));
  expect(reads[0].args.since).toBe("");
  expect(reads[1].args.since).toBe("2026-11-08T19:00:00Z");
  expect(await page.evaluate(()=>calls.some(c=>["propose_change","add_signal","prepare_portfolio_review"].includes(c.name)))).toBe(false);
});

test("a project-status tool result can bootstrap its card directly", async({page})=>{
  await page.goto("/?scenario=project-direct");
  const card=page.frameLocator("iframe");
  await expect(card.locator("#project-status")).toContainText("Validation gate");
  await expect(card.getByRole("button",{name:"Projects",exact:true})).toHaveAttribute("aria-current","page");
  await expect(card.locator("#attention")).toBeHidden();
});

test("project text stays inert and fits the mobile card in dark mode", async({page})=>{
  const card=await projectView(page,"project-malicious");
  await expect(card.locator("#project-status")).toContainText("<img src=x");
  await expect(card.locator("#project-status img")).toHaveCount(0);
  await page.locator("iframe").evaluate(frame=>{frame.style.width="360px";});
  const frame=page.frames().find(f=>f.url().endsWith("/app"));
  await frame.evaluate(()=>{document.documentElement.dataset.theme="dark";});
  expect(await frame.evaluate(()=>document.documentElement.scrollWidth<=document.documentElement.clientWidth)).toBe(true);
  expect(await page.evaluate(()=>window.hacked)).toBeUndefined();
});

test("a late project read cannot reopen a section the user left", async({page})=>{
  const card=await projectView(page,"project-slow");
  await expect.poll(()=>page.evaluate(()=>typeof window.releaseProject)).toBe("function");
  await card.getByRole("button",{name:"Help and support",exact:true}).click();
  await page.evaluate(()=>releaseProject());
  await expect(card.locator("#project-status")).not.toContainText("Validation gate");
  await expect(card.locator("#support")).toBeVisible();
});

test("changing accounts clears project content and previous-view timestamps", async({page})=>{
  const card=await projectView(page);
  await expect(card.locator("#project-status")).toContainText("Validation gate");
  await page.evaluate(()=>changeUser());
  await card.getByRole("button",{name:"← Back to projects",exact:true}).click();
  await card.getByRole("button",{name:"Refresh saved information",exact:true}).click();
  await expect(card.locator("#project-status")).toBeEmpty();
  await card.getByRole("button",{name:"View project status",exact:true}).click();
  await expect(card.locator("#project-status")).toContainText("Validation gate");
  const reads=await page.evaluate(()=>calls.filter(c=>c.name==="get_project_status"));
  expect(reads.at(-1).args.since).toBe("");
});

test("revoked project access clears old detail before showing the refusal", async({page})=>{
  const card=await projectView(page);
  await expect(card.locator("#project-status")).toContainText("Validation gate");
  await page.evaluate(()=>{window.denyProject=true;});
  await card.getByRole("button",{name:"← Back to projects",exact:true}).click();
  await card.getByRole("button",{name:"View project status",exact:true}).click();
  await expect(card.locator("#notice")).toContainText("No project");
  await expect(card.locator("#project-status")).toBeEmpty();
});


test("project navigation and evidence actions work from the keyboard", async({page})=>{
  const card=await open(page);
  const projects=card.getByRole("button",{name:"Projects",exact:true});
  await projects.focus();await projects.press("Enter");
  const openStatus=card.getByRole("button",{name:"View project status",exact:true});
  await openStatus.focus();await openStatus.press("Enter");
  await expect(card.locator("#project-status")).toBeFocused();
  const evidence=card.locator("#project-status").getByRole("button",{name:"View evidence",exact:true}).first();
  await evidence.focus();await evidence.press("Enter");
  await expect(card.locator("#project-evidence")).toBeFocused();
  await expect(card.locator("#project-evidence")).toContainText("Source passage");
});


test("a project list from a newly switched connector account is never rendered under the old header",async({page})=>{
  const card=await open(page,"project-list-account");
  await card.getByRole("button",{name:"Projects",exact:true}).click();
  await expect(card.locator("#notice")).toContainText("workspace changed");
  await expect(card.locator("#project-list")).toBeEmpty();
  await expect(card.locator("#projects")).not.toContainText("PRIVATE_ACCOUNT_B");
});

test("evidence from a newly switched connector account is cleared before display",async({page})=>{
  const card=await projectView(page,"project-evidence-account");
  await expect(card.locator("#project-status")).toContainText("Validation gate");
  await card.locator("#project-status").getByRole("button",{name:"View evidence",exact:true}).first().click();
  await expect(card.locator("#notice")).toContainText("workspace changed");
  await expect(card.locator("#project-evidence")).toBeEmpty();
  await expect(card.locator("#projects")).not.toContainText("PRIVATE_ACCOUNT_B");
});

test("a late host notification cannot replace Support with Projects",async({page})=>{
  const card=await open(page);
  await card.getByRole("button",{name:"Help and support",exact:true}).click();
  await page.evaluate(()=>emitProject());
  await expect(card.locator("#support")).toBeVisible();
  await expect(card.locator("#project-status")).toBeEmpty();
});

test("malformed project records leave no partial detail",async({page})=>{
  const card=await projectView(page,"project-malformed");
  await expect(card.locator("#notice")).toContainText("incomplete project record");
  await expect(card.locator("#project-status")).toBeEmpty();
});

test("all change pages are visited before the previous-view timestamp advances",async({page})=>{
  const card=await projectView(page,"project-pages");
  await expect(card.locator("#project-status")).toContainText("Validation gate");
  await card.getByRole("button",{name:"← Back to projects",exact:true}).click();
  await card.getByRole("button",{name:"View project status",exact:true}).click();
  await card.locator("#project-status details summary").filter({hasText:"6 decisions recorded"}).click();
  await expect(card.locator("#project-status")).toContainText("Showing 1–5 of 6 decisions");
  await card.getByRole("button",{name:"← Back to projects",exact:true}).click();
  await card.getByRole("button",{name:"View project status",exact:true}).click();
  await card.locator("#project-status details summary").filter({hasText:"6 decisions recorded"}).click();
  await card.getByRole("button",{name:"Next change page",exact:true}).click();
  await expect(card.locator("#project-status")).toContainText("Showing 6–6 of 6 decisions");
  const reads=await page.evaluate(()=>calls.filter(c=>c.name==="get_project_status"));
  expect(reads.at(-1).args.changes_before).toBe("12121212-1212-4212-8212-121212121212");
  expect(reads.at(-1).args.changes_until).toBe("2026-11-08T20:00:00Z");
  expect(reads.at(-2).args.since).toBe("2026-11-08T19:00:00Z");
  expect(reads.at(-2).args.since).toBe(reads.at(-3).args.since);
  await card.getByRole("button",{name:"← Back to projects",exact:true}).click();
  await card.getByRole("button",{name:"View project status",exact:true}).click();
  await expect(card.locator("#project-status")).toContainText("Validation gate");
  const finalRead=await page.evaluate(()=>calls.filter(c=>c.name==="get_project_status").at(-1));
  expect(finalRead.args.since).toBe("2026-11-08T20:00:00Z");
});


test("a late host project result cannot replace Today evidence",async({page})=>{
  const card=await open(page);
  await card.getByRole("button",{name:"Review change",exact:true}).click();
  await expect(card.locator("#detail")).toContainText("Source passage");
  await page.evaluate(()=>emitProject());
  await expect(card.locator("#detail")).toBeVisible();
  await expect(card.locator("#project-status")).toBeEmpty();
});


test("an incomplete final change page does not advance the timestamp",async({page})=>{
  const card=await projectView(page,"project-incomplete-page");
  await expect(card.locator("#notice")).toContainText("incomplete project record");
  await expect(card.locator("#project-status")).toBeEmpty();
  await page.evaluate(()=>{window.repairProject=true;});
  await card.getByRole("button",{name:"← Back to projects",exact:true}).click();
  await card.getByRole("button",{name:"View project status",exact:true}).click();
  await expect(card.locator("#project-status")).toContainText("Validation gate");
  const reads=await page.evaluate(()=>calls.filter(c=>c.name==="get_project_status"));
  expect(reads.at(-1).args.since).toBe("");
});

test("Today is calm: one summary line, a dot per item, and only the first action emphasized", async ({ page }) => {
  const card = await open(page, "many-items");
  await expect(card.locator("#today-summary")).toHaveText("6 need you");
  await expect(card.locator("#attention-list .finding-card")).toHaveCount(3);
  await expect(card.locator("#attention-list button.primary")).toHaveCount(1);
  await expect(card.locator("#attention-list .finding-card").first().locator("button.primary")).toHaveCount(1);
  await expect(card.locator("#attention-list .pill, #attention-list .tag, #attention-list .project-chip")).toHaveCount(0);
  await expect(card.locator('#attention-list [role="img"][aria-label="High priority"]').first()).toBeVisible();
});

test("the source note speaks to a person and never shows the instruction written for the assistant", async ({ page }) => {
  const card = await open(page, "stale-sources");
  const note = card.locator("#attention-list .source-warning");
  await expect(note).toContainText("1 of 3 sources may be out of date.");
  await expect(note).not.toContainText("Say so");
  await expect(note).not.toContainText("do not present");
});

test("an empty queue leads with one calm sentence and the caveat after it", async ({ page }) => {
  const card = await open(page, "empty-queue");
  const text = await card.locator("#attention-list").innerText();
  expect(text.indexOf("Nothing needs you right now")).toBeGreaterThanOrEqual(0);
  expect(text.indexOf("Nothing needs you right now")).toBeLessThan(text.indexOf("No sources are connected yet"));
  await expect(card.locator("#today-summary")).toHaveText("");
});

test("a host that hands over the wrapped answer already parsed still renders Today", async ({ page }) => {
  const card = await open(page, "parsed-wrapper");
  await expect(card.locator("#today-summary")).toHaveText("1 needs you");
});

test("an unreadable response says so instead of sitting on Connecting", async ({ page }) => {
  await page.goto("/?scenario=garbled");
  await expect(page.frameLocator("iframe").locator("#notice")).toContainText("could not read");
});

test("without the decide permission the card offers no approve button", async ({ page }) => {
  const card = await open(page, "normal");
  await card.getByRole("button", { name: "Review change" }).click();
  await expect(card.getByRole("button", { name: "Approve change" })).toHaveCount(0);
  await expect(card.getByRole("button", { name: "Review in Ondatrace" })).toBeVisible();
});

test("a person can approve from the card after one confirmation", async ({ page }) => {
  const card = await open(page, "decide");
  await card.getByRole("button", { name: "Review change" }).click();
  await card.getByRole("button", { name: "Approve change" }).click();
  await expect(card.locator(".decision-confirm")).toContainText("May 1 → May 15");
  expect(await page.evaluate(() => window.calls.filter((c) => c.name === "decide_proposal").length)).toBe(0);
  await card.getByRole("button", { name: "Yes, approve" }).click();
  await expect(card.locator("#notice")).toContainText("Approved. The change is now in the project.");
  const sent = await page.evaluate(() => window.calls.filter((c) => c.name === "decide_proposal").map((c) => c.args));
  expect(sent).toHaveLength(1);
  expect(sent[0]).toMatchObject({ decision: "accept", proposal_id: "33333333-3333-4333-8333-333333333333" });
  expect(sent[0].expected_org_id).toBeTruthy();
  await expect(card.locator("#today-summary")).toBeVisible();
});

test("cancelling the confirmation sends nothing", async ({ page }) => {
  const card = await open(page, "decide");
  await card.getByRole("button", { name: "Review change" }).click();
  await card.getByRole("button", { name: "Approve change" }).click();
  await card.getByRole("button", { name: "Cancel" }).click();
  await expect(card.locator(".decision-confirm")).toBeHidden();
  expect(await page.evaluate(() => window.calls.filter((c) => c.name === "decide_proposal").length)).toBe(0);
});

test("declining is one click and a refusal from the server is shown, not hidden", async ({ page }) => {
  const card = await open(page, "decide-error");
  await card.getByRole("button", { name: "Review change" }).click();
  await card.getByRole("button", { name: "Decline" }).click();
  await expect(card.locator("#notice")).toContainText("Only the project's manager confirms this");
  await expect(card.getByRole("button", { name: "Decline" })).toBeEnabled();
});

test("a host whose text answer is itself the {result: json} wrapper still renders Today", async ({ page }) => {
  const card = await open(page, "wrapped-text");
  await expect(card.locator("#today-summary")).toHaveText("1 needs you");
  await card.getByRole("button", { name: "Refresh saved information" }).click();
  await expect(card.locator("#notice")).toContainText("Saved records refreshed");
});
