import { test, expect } from "@playwright/test";

test("Setup is reachable and a zero-source workspace has a source-recovery link", async ({page}) => {
  await page.goto("/?scenario=empty-queue");
  const card = page.frameLocator("iframe");
  await card.getByRole("button", {name:"Setup",exact:true}).click();
  await expect(card.locator("#setup-list")).toContainText("Nothing saved yet.");
  await expect(card.locator("#setup-list")).toContainText("People");
  await expect(card.locator("#setup-list")).toContainText("Read");
  await card.getByRole("button", {name:"How to connect"}).click();
  await expect.poll(() => page.evaluate(() => window.openedLink)).toContain("/sources");
  await card.getByRole("button", {name:"Today"}).click();
  await expect(card.locator("#attention-list")).toContainText("No sources are connected yet");
  await card.getByRole("button", {name:"How to connect tools in Claude"}).click();
  await expect.poll(() => page.evaluate(() => window.openedLink)).toContain("/sources");
});

test("Support moves to the help button and still shows its content", async ({page}) => {
  await page.goto("/");
  const card = page.frameLocator("iframe");
  await expect(card.locator(".workspace-nav button")).toHaveCount(4);
  await card.getByRole("button", {name:"Help and support"}).click();
  await expect(card.locator("#support")).toBeVisible();
  await expect(card.getByRole("heading", {name:"Support"})).toBeVisible();
  await card.getByRole("button", {name:"Setup",exact:true}).click();
  await expect(card.locator("#setup")).toBeVisible();
  await expect(card.locator("#support")).toBeHidden();
});

test("Projects display a human-readable status and date", async ({page}) => {
  await page.goto("/");
  const card = page.frameLocator("iframe");
  await card.getByRole("button", {name:"Projects",exact:true}).click();
  await expect(card.locator("#project-list")).toContainText("At risk");
  await expect(card.locator("#project-list")).not.toContainText("at_risk");
  await expect(card.locator("#project-list")).toContainText("May 15, 2027");
});

test("a project's page uses plain words and dates, never internal labels", async ({page}) => {
  await page.goto("/?scenario=project-direct");
  const card = page.frameLocator("iframe");
  const status = card.locator("#project-status");
  await expect(status.locator(".project-health")).toHaveText("At risk");
  await expect(status.locator(".forecast-value")).toHaveText("Target completion: May 15, 2027");
  await expect(status).toContainText("May 10, 2027 · Open · Priya");
  await expect(status).toContainText("High · Proposed change");
  await expect(status).not.toContainText("at_risk");
  await expect(status).not.toContainText("2027-05-1");
  await expect(status).not.toContainText("Time unavailable");
});

test("Meeting disclosure reports closed and open state", async ({page}) => {
  await page.goto("/?scenario=schedule-zoom");
  const card = page.frameLocator("iframe");
  await card.getByRole("button", {name:"Review finding"}).first().click();
  const calendar = card.getByRole("button", {name:"Set up a meeting"});
  await calendar.click();
  const toggle = card.getByRole("button", {name:/Create in Zoom \/ Webex/});
  await expect(toggle).toHaveAttribute("aria-expanded","false");
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded","true");
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded","false");
});

test("a forecast preview retains the permission explanation and offers connection help", async ({page}) => {
  await page.goto("/?scenario=schedule-preview-readonly");
  const card = page.frameLocator("iframe");
  await card.getByRole("button", {name:"Review finding"}).first().click();
  await card.getByRole("button", {name:"Change the Vendor launch target date in Ondatrace",exact:true}).click();
  await card.getByLabel("New target date").fill("2027-05-20");
  await expect(card.getByText("Not saved yet.")).toBeVisible();
  await expect(card.getByRole("button", {name:"Save new target date",exact:true})).toBeDisabled();
  await expect(card.locator("#detail")).toContainText("Saving needs Decide permission");
  await card.getByRole("button", {name:"Connection help",exact:true}).click();
  await expect(card.locator("#setup")).toBeVisible();
  await expect(card.locator("#setup-list")).toContainText("reconnect in Claude");
  await card.getByRole("button", {name:"Connection settings"}).click();
  await expect.poll(() => page.evaluate(() => window.openedLink)).toBe("https://app.example.com/account/assistants");
  expect(await page.evaluate(() => calls.some(c => c.name === "forecast_date" && c.args.mode === "save"))).toBe(false);
});

test("supporting evidence precedes actions and remains folded until opened", async ({page}) => {
  await page.goto("/?scenario=schedule-zoom");
  const card = page.frameLocator("iframe");
  await card.getByRole("button", {name:"Review finding"}).first().click();
  const evidence = card.locator(".finding-evidence");
  await expect(evidence).not.toHaveAttribute("open", "");
  await expect(evidence.locator("article")).toBeHidden();
  const frame = page.frames().find(f => f.url().endsWith("/app"));
  expect(await frame.evaluate(() => Boolean(document.querySelector(".finding-evidence")
    .compareDocumentPosition(document.querySelector(".actions-heading")) & Node.DOCUMENT_POSITION_FOLLOWING))).toBe(true);
  await evidence.locator("summary").click();
  await expect(evidence.locator("article")).toBeVisible();
});

test("a late workspace notification preserves the open finding but an account change clears it", async ({page}) => {
  await page.goto("/?scenario=schedule-zoom");
  const card = page.frameLocator("iframe");
  await card.getByRole("button", {name:"Review finding"}).first().click();
  await page.evaluate(() => window.emitWorkspace());
  await expect(card.locator("#detail")).toBeVisible();
  await expect(card.getByRole("heading",{name:"Testing date needs review"})).toBeVisible();
  await page.evaluate(() => { window.changeUser(); window.emitWorkspace(); });
  await expect(card.locator("#detail")).toBeEmpty();
  await expect(card.locator("#attention-list")).toBeVisible();
});

test("Setup handles stale sources and account changes without showing administrator controls", async ({page}) => {
  await page.goto("/?scenario=stale-sources");
  const card = page.frameLocator("iframe");
  await card.getByText("Which sources",{exact:true}).click();
  await card.getByRole("button", {name:"Check Setup",exact:true}).click();
  await card.getByText("Source details",{exact:true}).click();
  await expect(card.locator("#setup-list")).toContainText("Jira");
  await expect(card.locator("#setup-list img")).toHaveCount(0);
  await expect(card.getByRole("button", {name:/Invite|Make Admin|Promote to Owner/})).toHaveCount(0);
  await page.evaluate(() => window.changeOrg());
  await card.getByRole("button",{name:"Refresh saved information",exact:true}).click();
  await expect(card.locator("#scope")).toContainText("Other PMO");
  await card.getByRole("button",{name:"How to connect"}).click();
  await expect.poll(() => page.evaluate(() => window.openedLink)).toContain("22222222-2222-4222-8222-222222222222/sources");
});

for (const width of [360, 1000]) for (const theme of ["light", "dark"]) {
  test(`Setup fits ${width}px in ${theme} mode with keyboard-accessible help`, async ({page}) => {
    await page.goto("/?scenario=readonly");
    const card = page.frameLocator("iframe");
    await page.locator("iframe").evaluate((frame, width) => { frame.style.width = width + "px"; }, width);
    const frame = page.frames().find(f => f.url().endsWith("/app"));
    await frame.evaluate(theme => { document.documentElement.dataset.theme = theme; }, theme);
    await card.getByRole("button",{name:"Setup",exact:true}).click();
    await expect(card.locator("#setup-list")).toContainText("Read");
    await expect(card.locator("#setup-list")).not.toContainText("Read · Suggest");
    expect(await frame.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    const help = card.getByRole("button",{name:"Help and support",exact:true});
    await help.focus();
    await help.press("Enter");
    await expect(card.locator("#support")).toBeVisible();
    await expect(help).toHaveAttribute("aria-pressed","true");
  });
}

test("clicking a project row opens its saved status without writing", async ({page}) => {
  await page.goto("/");
  const card = page.frameLocator("iframe");
  await card.getByRole("button",{name:"Projects",exact:true}).click();
  const title = card.locator("#project-list h3").first();
  await expect(title).toBeVisible();
  const bounds = await title.boundingBox();
  // The row's native button deliberately covers its title; click the visual title position.
  await page.mouse.click(bounds.x + bounds.width / 2, bounds.y + bounds.height / 2);
  await expect(card.locator("#project-status")).toBeVisible();
  expect(await page.evaluate(() => calls.filter(c => !["open_ondatrace","list_projects","get_project_status"].includes(c.name)))).toEqual([]);
});
