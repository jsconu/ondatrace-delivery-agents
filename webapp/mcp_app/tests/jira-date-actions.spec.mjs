import {test, expect} from "@playwright/test";

test("a Jira date check uses the ticket dates, then records the reply without editing a forecast", async ({page}) => {
  await page.goto("/?scenario=schedule-jira");
  const card = page.frameLocator("iframe");
  await card.getByRole("button",{name:"Review finding"}).first().click();
  await expect(card.getByRole("button",{name:/target date in Ondatrace/})).toHaveCount(0);
  await card.getByRole("button",{name:"Ask for a date check"}).click();
  await expect(card.getByLabel("Recipient email address")).toHaveValue("owner@example.com");
  await card.getByRole("button",{name:"Send email"}).click();
  await expect(card.getByText("Date check sent to owner@example.com.")).toBeVisible();
  await card.getByText("Record a reply",{exact:true}).click();
  await card.getByLabel("What was confirmed?").selectOption("approved");
  await card.getByLabel("Who confirmed it", {exact:false}).fill("Morgan confirmed May 19.");
  await card.getByRole("button",{name:"Save reply"}).click();
  await expect(card.getByText("May 19, 2027 confirmed · Jira update pending",{exact:true})).toBeVisible();
  expect(await page.evaluate(()=>calls.filter(c=>c.name==="forecast_date").length)).toBe(0);
});
