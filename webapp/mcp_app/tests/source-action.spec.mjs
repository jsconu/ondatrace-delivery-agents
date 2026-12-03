import { test, expect } from "@playwright/test";

for (const view of ["Today", "Projects"]) {
  test(`${view} source warning opens the current organization's Sources page without writing`, async ({ page }) => {
    await page.goto("/?scenario=stale-sources");
    const card = page.frameLocator("iframe");
    await expect(card.locator("#scope")).toContainText("Pilot PMO");
    if (view === "Projects") {
      await card.getByRole("button", { name: "Projects", exact: true }).click();
      await card.getByRole("button", { name: "View project status", exact: true }).click();
    }
    const warning = card.locator(view === "Today" ? "#attention-list .source-warning" : "#project-status .source-warning");
    await expect(warning.locator("details")).not.toHaveAttribute("open", "");
    await warning.locator("summary").click();
    const before = await page.evaluate(() => calls.length);
    await warning.getByRole("button", { name: "How to connect tools in Claude", exact: true }).click();
    await expect.poll(() => page.evaluate(() => window.openedLink)).toBe(
      "https://app.example.com/orgs/11111111-1111-4111-8111-111111111111/sources");
    expect(await page.evaluate(() => calls.length)).toBe(before);
  });
}
