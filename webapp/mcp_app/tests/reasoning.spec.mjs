import { test, expect } from "@playwright/test";

for (const owner of ["Today", "Projects"]) {
  test(`${owner} detail shows a next step and folded, inert reasoning`, async ({ page }) => {
    await page.goto("/?scenario=reasoning");
    const card = page.frameLocator("iframe");
    await expect(card.locator("#scope")).toContainText("Pilot PMO");
    if (owner === "Projects") {
      await card.getByRole("button", {name:"Projects",exact:true}).click();
      await card.getByRole("button", {name:"View project status",exact:true}).click();
      await card.locator("#project-status").getByRole("button", {name:"View evidence",exact:true}).first().click();
    } else await card.getByRole("button", {name:"Review change",exact:true}).click();
    const panel = card.locator(owner === "Projects" ? "#project-evidence" : "#detail");
    await expect(panel.locator(".next-step")).toHaveText("Next step: Check the date with Priya before proposing a change.");
    const details = panel.locator(".connection-reasoning");
    await expect(details).not.toHaveAttribute("open", "");
    const summary = details.locator("summary");
    await expect(summary).toHaveText("How Ondatrace connected this (4 steps)");
    await summary.focus();
    await page.keyboard.press("Enter");
    await expect(details).toHaveAttribute("open", "");
    await expect(details.locator("strong")).toHaveText(["From evidence:", "Inference:", "Policy:", "Unclassified:"]);
    await expect(details.locator("img")).toHaveCount(0);
    expect(await page.evaluate(() => window.hacked)).toBeUndefined();
  });
}

test("older answers omit the optional next step and explanation cleanly", async ({page}) => {
  await page.goto("/");
  const card=page.frameLocator("iframe");
  await card.getByRole("button", {name:"Review change",exact:true}).click();
  await expect(card.locator("#detail h1")).toHaveText("Testing date needs review");
  await expect(card.locator(".next-step, .connection-reasoning")).toHaveCount(0);
});
