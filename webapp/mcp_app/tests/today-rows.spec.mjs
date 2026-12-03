import { test, expect } from "@playwright/test";

test("a Today row keeps its reason and adds a next step only where the server wrote one for that finding", async ({ page }) => {
  await page.goto("/?scenario=today-rows");
  const card = page.frameLocator("iframe");
  await expect(card.locator("#today-summary")).toHaveText("4 need you");
  await card.getByRole("button", { name: "Show 1 more" }).click();
  const rows = card.locator("#attention-list .finding-card");
  await expect(rows).toHaveCount(4);

  // A finding with specific advice: reason first, then the step, as inert text.
  await expect(rows.nth(0).locator(".item-sub")).toContainText("That is after Portal 2.0's customer commitment of November 23.");
  await expect(rows.nth(0).locator(".item-next")).toHaveText(
    'Next: Agree with the owners <img src=x onerror="window.hacked=true"> whether to change the commitment or the plan.');
  expect(await page.evaluate(() => window.hacked)).toBeFalsy();
  await expect(rows.nth(0).getByRole("button")).toHaveText("Review finding");

  // Awaiting recheck, a decision's stock sentence, and a finding with no advice: the reason only.
  for (const index of [1, 2, 3]) {
    await expect(rows.nth(index).locator(".item-sub")).not.toBeEmpty();
    await expect(rows.nth(index).locator(".item-next")).toHaveCount(0);
  }
  await expect(rows.nth(2).getByRole("button")).toHaveText("Review decision");
  await expect(rows.nth(3).getByRole("button")).toHaveText("Review finding");
});

test("opening a finding from its Today row reads it and records nothing", async ({ page }) => {
  await page.goto("/?scenario=today-rows");
  const card = page.frameLocator("iframe");
  await card.getByRole("button", { name: "Review finding" }).first().click();
  await expect(card.locator("#detail h1")).toBeVisible();
  const names = await page.evaluate(() => calls.map((call) => call.name || call));
  expect(names.filter((name) => name !== "get_attention_item")).toEqual([]);
});

test("a finding shows its reason in large type with the server's context lines under it", async ({page}) => {
  await page.goto("/?scenario=schedule-zoom");
  const card=page.frameLocator("iframe");
  await card.getByRole("button",{name:"Review finding"}).first().click();
  const context=card.getByRole("list",{name:"Context"});
  await expect(context.getByText("The decision by Morgan on Nov 8, 2026: Move the launch to November 21.")).toBeVisible();
  const size=await card.locator(".finding-reason").evaluate(e=>parseFloat(getComputedStyle(e).fontSize));
  expect(size).toBeGreaterThanOrEqual(18);
});

test("Today detail transition is internal, interruptible and respects reduced motion", async ({page}) => {
  await page.goto("/?scenario=today-rows");
  const card = page.frameLocator("iframe");
  await card.getByRole("button", {name:"Review finding"}).first().click();
  const detail = card.locator('#attention [data-view="detail"]');
  await expect(detail).toBeVisible();
  await expect(detail).toHaveClass(/motion-enter/);
  const motion = await detail.evaluate(node => ({
    name: getComputedStyle(node).animationName,
    duration: getComputedStyle(node).animationDuration
  }));
  expect(motion.name).toContain("ondatrace-detail-enter");
  expect(motion.duration).not.toBe("0s");
  await card.getByRole("button", {name:"Back to Today"}).click();
  await expect(card.locator('#attention [data-view="list"]')).toBeVisible();
  await card.getByRole("button", {name:"Review finding"}).first().click();
  await expect(detail).toBeVisible();
});

test("reduced-motion users see immediate detail without a transform animation", async ({page}) => {
  await page.emulateMedia({reducedMotion:"reduce"});
  await page.goto("/?scenario=today-rows");
  const card = page.frameLocator("iframe");
  await card.getByRole("button", {name:"Review finding"}).first().click();
  const detail = card.locator('#attention [data-view="detail"]');
  await expect(detail).toBeVisible();
  expect(await detail.evaluate(node => getComputedStyle(node).animationName)).toBe("none");
});

test("Completed suggestions are accessible from the MCP card through the authorized web app", async ({page}) => {
  await page.goto("/?scenario=today-rows");
  const card = page.frameLocator("iframe");
  await card.getByRole("button", {name:"Completed suggestions in web app"}).click();
  await expect.poll(() => page.evaluate(() => window.openedLink)).toBe(
    "https://app.example.com/orgs/11111111-1111-4111-8111-111111111111/today/history?status=completed"
  );
  // This is just a navigation link; it must not issue a mutation or query a new source.
  expect(await page.evaluate(() => calls.length)).toBe(0);
});
