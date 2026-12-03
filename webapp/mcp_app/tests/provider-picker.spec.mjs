import { test, expect } from "@playwright/test";

for (const theme of ["light","dark"]) {
  test(theme+" sender options have provider marks and keyboard selection", async ({page}) => {
    await page.goto("/?scenario=schedule-provider-picker"+(theme==="dark"?"-dark":""));
    const card=page.frameLocator("iframe");
    await card.getByRole("button",{name:"Review finding"}).first().click();
    await card.getByRole("button",{name:"Ask someone to confirm the date"}).click();
    const picker=card.getByRole("combobox",{name:"Send using",exact:true});
    await picker.click();
    const menu=card.getByRole("listbox",{name:"Send using"});
    await expect(menu.locator("svg.provider-mark")).toHaveCount(6);
    await menu.getByRole("option",{name:"Webex message from pm@example.com",exact:true}).click();
    await expect(picker).toContainText("Webex message from pm@example.com");
    await expect(picker.locator("svg.provider-mark")).toHaveCount(1);
    await expect(card.getByRole("button",{name:"Send in Webex",exact:true})).toBeVisible();
    await picker.focus();
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("End");
    await page.keyboard.press("Enter");
    await expect(picker).toContainText("Slack · #migration");
    await expect(picker).toBeFocused();
    await picker.click();
    await page.keyboard.press("Escape");
    await expect(picker).toHaveAttribute("aria-expanded","false");
    expect(await page.evaluate(()=>calls.filter(c=>c.name==="send_followup_message").length)).toBe(0);
  });
}
