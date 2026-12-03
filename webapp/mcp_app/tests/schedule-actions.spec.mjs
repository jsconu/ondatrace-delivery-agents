import { test, expect } from "@playwright/test";

test("PM can verify an external date and preview and save only the internal forecast from a finding", async ({page}) => {
  await page.goto("/?scenario=schedule-actions");
  const card = page.frameLocator("iframe");
  await card.getByRole("button",{name:"Review finding"}).first().click();
  await card.getByText("Ask someone to confirm the date",{exact:true}).click();
  await card.getByText("Prefer a task in Ondatrace instead?",{exact:true}).click();
  await card.getByLabel("Who should verify this date?").selectOption("owner");
  await card.getByRole("button",{name:"Assign in Ondatrace"}).click();
  await expect(card.getByText("Date check assigned to Morgan in Ondatrace.")).toBeVisible();
  await card.getByText("Change the Vendor launch target date in Ondatrace",{exact:true}).click();
  await expect(card.getByText("Target date in Ondatrace today: May 15, 2027.")).toBeVisible();
  // The reason for the change sits inside the form, so it stays in view while the date is picked.
  await expect(card.locator(".forecast-context")).toContainText("Testing date needs review");
  await expect(card.locator(".forecast-context")).toContainText("A source suggests a later date.");
  await expect(card.getByRole("button",{name:"Preview change"})).toHaveCount(0);
  await expect(card.getByRole("button",{name:"Save new target date"})).toBeDisabled();
  await expect(card.getByText(/stored only in Ondatrace/)).toBeVisible();
  expect(await page.evaluate(() => calls.filter(c => c.name === "forecast_date").length)).toBe(0);
  await card.getByLabel("New target date").fill("2027-05-29");
  // Picking a date checks linked projects without a second button; Save is the only click.
  await expect(card.getByText("Not saved yet.")).toBeVisible();
  await expect(card.getByText("Vendor launch target date: May 15, 2027 → May 29, 2027 (14 days later).")).toBeVisible();
  expect(await page.evaluate(() => calls.filter(c => c.name === "forecast_date").map(c => c.args.mode))).toEqual(["preview"]);
  await card.getByRole("button",{name:"Save new target date"}).click();
  await expect(card.getByText("Morgan changed the Ondatrace target date to May 29, 2027. Your other tools weren't changed.")).toBeVisible();
});

test("the date form suggests a date, names who to check with, and still saves only on Save", async ({page}) => {
  await page.goto("/?scenario=schedule-guided");
  const card = page.frameLocator("iframe");
  await card.getByRole("button",{name:"Review finding"}).first().click();
  await card.getByRole("button",{name:"Change the Vendor launch target date in Ondatrace",exact:true}).click();
  await expect(card.getByLabel("New target date")).toHaveValue("2027-05-29");
  await expect(card.getByText("Suggested: May 29, 2027. A proposed change to this date is already waiting on Today. Change it if you know better.")).toBeVisible();
  await expect(card.getByText("This date is yours to change. Others depend on it, so reach out to these people first:")).toBeVisible();
  await expect(card.getByText("You don't have to wait for a reply to save. To ask now, use the other actions on this finding.")).toBeVisible();
  await expect(card.locator(".forecast-align li")).toHaveText(["Morgan · Approved the change this finding follows",
    '<img src=x onerror="window.hacked=true"> · In the evidence (Email)']);
  expect(await page.evaluate(() => window.hacked)).toBeUndefined();
  // The suggested date is checked as soon as the form opens, and nothing is saved by that.
  await expect(card.getByText("Vendor launch target date: May 15, 2027 → May 29, 2027 (14 days later).")).toBeVisible();
  expect(await page.evaluate(() => calls.filter(c => c.name === "forecast_date").map(c => c.args.mode))).toEqual(["preview"]);
  // Changing the date re-checks, and a stale check cannot enable Save for another date.
  await card.getByLabel("New target date").fill("2027-06-05");
  await expect(card.getByText("Vendor launch target date: May 15, 2027 → June 5, 2027 (21 days later).")).toBeVisible();
  await card.getByRole("button",{name:"Save new target date"}).click();
  await expect(card.getByText("Morgan changed the Ondatrace target date to June 5, 2027. Your other tools weren't changed.")).toBeVisible();
  expect(await page.evaluate(() => calls.filter(c => c.name === "forecast_date" && c.args.mode === "save").map(c => c.args.new_date))).toEqual(["2027-06-05"]);
});

test("the action the server recommends is shown first and labelled, and the rest keep their order", async ({page}) => {
  const order = card => card.locator("#detail .schedule-action > button").allInnerTexts();
  // No recommendation: nothing moves and nothing is labelled.
  await page.goto("/?scenario=schedule-actions");
  let card = page.frameLocator("iframe");
  await card.getByRole("button",{name:"Review finding"}).first().click();
  await expect(card.locator(".recommended-action")).toHaveCount(0);
  await expect(card.getByText("Other things you can do")).toHaveCount(0);
  const usual = await order(card);
  expect(usual[0]).toBe("Ask someone to confirm the date");
  // A suggested date: the date form moves to the top under a label, with the reason.
  await page.goto("/?scenario=schedule-guided");
  card = page.frameLocator("iframe");
  await card.getByRole("button",{name:"Review finding"}).first().click();
  const box = card.locator(".recommended-action");
  await expect(box.getByText("Suggested next step",{exact:true})).toBeVisible();
  await expect(box.getByText("Ondatrace has a date to suggest for Vendor launch. The date is yours to change. Others depend on it, so reach out to Morgan first.")).toBeVisible();
  await expect(box.getByRole("button",{name:"Change the Vendor launch target date in Ondatrace",exact:true})).toBeVisible();
  await expect(card.getByText("Other things you can do",{exact:true})).toBeVisible();
  const guided = await order(card);
  expect(guided[0]).toBe("Change the Vendor launch target date in Ondatrace");
  expect(guided.slice(1)).toEqual(usual.filter(name => name !== guided[0]));
  // The promoted form still works where it now sits.
  await box.getByRole("button",{name:"Change the Vendor launch target date in Ondatrace",exact:true}).click();
  await expect(box.getByLabel("New target date")).toHaveValue("2027-05-29");
  // Asking first: the ask form is the one promoted.
  await page.goto("/?scenario=schedule-ask-first");
  card = page.frameLocator("iframe");
  await card.getByRole("button",{name:"Review finding"}).first().click();
  await expect(card.locator(".recommended-action").getByRole("button",{name:"Ask someone to confirm the date",exact:true})).toBeVisible();
  await expect(card.locator(".recommended-action").getByText("The date needs confirming before anything changes.")).toBeVisible();
});

test("one Send click prepares and sends the visible email exactly once", async ({page}) => {
  await page.goto("/?scenario=schedule-actions");
  const card = page.frameLocator("iframe");
  await card.getByRole("button",{name:"Review finding"}).first().click();
  await card.getByRole("button",{name:"Ask someone to confirm the date"}).click();
  await expect(card.getByRole("combobox",{name:"Send using",exact:true})).toContainText("My Microsoft account");
  await card.getByLabel("Recipient email address").fill("owner@example.com");
  await card.getByLabel("Message",{exact:true}).fill("Can you verify the date?");
  expect(await page.evaluate(() => calls.filter(c=>c.name==="send_followup_message").length)).toBe(0);
  await card.getByRole("button",{name:"Send email",exact:true}).click();
  await expect(card.getByText("The provider accepted your message to owner@example.com.")).toBeVisible();
  expect(await page.evaluate(() => calls.filter(c=>c.name==="send_followup_message").length)).toBe(1);
});

test("Slack Send uses the visible channel and rapid clicks dispatch once", async ({page}) => {
  await page.goto("/?scenario=schedule-slack");
  const card=page.frameLocator("iframe");
  await card.getByRole("button",{name:"Review finding"}).first().click();
  await card.getByRole("button",{name:"Ask someone to confirm the date"}).click();
  await expect(card.getByText("Posts as the Ondatrace Slack app to #project")).toBeVisible();
  await expect(card.getByLabel("Recipient email address")).toBeHidden();
  await card.getByRole("button",{name:"Send to Slack",exact:true}).evaluate(button=>{button.click();button.click();});
  await expect(card.getByText("The provider accepted your message to C-TEST.")).toBeVisible();
  expect(await page.evaluate(()=>calls.filter(c=>c.name==="send_followup_message").length)).toBe(1);
});

test("Zoom Send shows the recipient but no subject and sends the visible direct message once", async ({page}) => {
  await page.goto("/?scenario=schedule-zoom");
  const card=page.frameLocator("iframe");
  await card.getByRole("button",{name:"Review finding"}).first().click();
  await card.getByRole("button",{name:"Ask someone to confirm the date"}).click();
  await expect(card.getByText("Sends from Zoom message from pm@example.com. The recipient must be one of your Zoom contacts.")).toBeVisible();
  await expect(card.getByLabel("Subject")).toBeHidden();
  await card.getByLabel("Recipient email address").fill("owner@example.com");
  await card.getByLabel("Message",{exact:true}).fill("Can you verify the date?");
  await card.getByRole("button",{name:"Send in Zoom",exact:true}).evaluate(button=>{button.click();button.click();});
  await expect(card.getByText("The provider accepted your message to owner@example.com.")).toBeVisible();
  expect(await page.evaluate(()=>calls.filter(c=>c.name==="send_followup_message").length)).toBe(1);
  expect(await page.evaluate(()=>calls.find(c=>c.name==="prepare_followup_message").args.transport)).toBe("zoom");
});

test("one Schedule click shows the host, timezone and invitation method and cannot create twice", async ({page}) => {
  await page.goto("/?scenario=schedule-zoom");
  const card=page.frameLocator("iframe");
  await card.getByRole("button",{name:"Review finding"}).first().click();
  await card.getByRole("button",{name:"Set up a meeting"}).click();
  await card.getByRole("button",{name:"Create in Zoom / Webex"}).click();
  await expect(card.getByText("Zoom sends the meeting link as a Team Chat message to each contact you name.")).toBeVisible();
  await card.getByLabel(/Start time/).fill("2030-01-01T10:30");
  await card.getByLabel("Invitee email addresses, separated by commas").fill("owner@example.com");
  await card.getByRole("button",{name:"Schedule and invite",exact:true}).evaluate(button=>{button.click();button.click();});
  await expect(card.getByText("Meeting scheduled.",{exact:true})).toBeVisible();
  await expect(card.getByText("https://zoom.us/j/123",{exact:true})).toBeVisible();
  expect(await page.evaluate(()=>calls.filter(c=>c.name==="schedule_followup_meeting").length)).toBe(1);
});

test("read-only Smartsheet access names a known editor and prepares a reviewed update request", async ({page}) => {
  await page.goto("/?scenario=schedule-smartsheet");
  const card=page.frameLocator("iframe");
  await card.getByRole("button",{name:"Review finding"}).first().click();
  await card.getByRole("button",{name:"Check Smartsheet access"}).click();
  await expect(card.getByText("You have read-only access to this plan's dates in Smartsheet.")).toBeVisible();
  await expect(card.getByRole("option",{name:"Morgan · Owner"})).toHaveCount(1);
  await expect(card.getByRole("button",{name:"Update Smartsheet",exact:true})).toHaveCount(0);
  await expect(card.getByRole("button",{name:"Change the Vendor launch target date in Ondatrace",exact:true})).toBeVisible();
  await card.getByRole("button",{name:"Request an update",exact:true}).click();
  const draft=card.locator(".source-update-draft");
  await expect(draft.getByLabel("Recipient email address")).toHaveValue("owner@example.com");
  await expect(draft.getByLabel("Message",{exact:true})).toHaveValue(/Could you take a look at Portal plan when you have a chance\?/);
  expect(await page.evaluate(()=>calls.filter(c=>c.name==="send_followup_message").length)).toBe(0);
});

test("unavailable Smartsheet sharing data never invents an editor", async ({page}) => {
  await page.goto("/?scenario=schedule-smartsheet-unavailable");
  const card=page.frameLocator("iframe");
  await card.getByRole("button",{name:"Review finding"}).first().click();
  await card.getByRole("button",{name:"Check Smartsheet access"}).click();
  await expect(card.getByText("We couldn't confirm who can edit this plan.")).toBeVisible();
  await expect(card.getByRole("button",{name:"Request an update",exact:true})).toHaveCount(0);
});

test("Set up a meeting fills in who and why and opens the person's calendar without scheduling anything", async ({page}) => {
  await page.goto("/?scenario=schedule-actions");
  const card=page.frameLocator("iframe");
  await card.getByRole("button",{name:"Review finding"}).first().click();
  await card.getByRole("button",{name:"Set up a meeting"}).click();
  await expect(card.getByLabel("Who to invite (email addresses, separated by commas)")).toHaveValue("morgan@example.com");
  await card.getByLabel("Add someone").fill("priya");
  await expect(card.getByRole("button",{name:/Sam Lee/})).toHaveCount(0);
  await card.getByRole("button",{name:/Priya Rao/}).click();
  await expect(card.getByLabel("Who to invite (email addresses, separated by commas)")).toHaveValue("morgan@example.com, priya@acme.com");
  await expect(card.getByLabel("What the invite says")).toHaveValue(/We need to talk about/);
  await card.getByRole("button",{name:"Open in Outlook"}).click();
  await expect(card.getByText(/Your calendar should now show a new event/)).toBeVisible();
  expect(await page.evaluate(()=>calls.filter(c=>c.name==="calendar_invite_link").length)).toBe(1);
  expect(await page.evaluate(()=>calls.filter(c=>c.name==="schedule_followup_meeting").length)).toBe(0);
});

test("a follow-up message starts in plain words, without the product's reasoning", async ({page}) => {
  await page.goto("/?scenario=schedule-actions");
  const card=page.frameLocator("iframe");
  await card.getByRole("button",{name:"Review finding"}).first().click();
  await card.getByRole("button",{name:"Ask someone to confirm the date"}).click();
  await expect(card.getByLabel("Subject")).toHaveValue("Please confirm the date for Vendor launch");
  await expect(card.getByLabel("Message",{exact:true})).toHaveValue("We need to confirm the date for Vendor launch.");
});

test("asking someone to confirm the date goes by email or chat, with people to pick from and a task as the alternative", async ({page}) => {
  await page.goto("/?scenario=schedule-zoom");
  const card=page.frameLocator("iframe");
  await card.getByRole("button",{name:"Review finding"}).first().click();
  await expect(card.getByRole("button",{name:"Draft a follow-up message"})).toHaveCount(0);
  await card.getByRole("button",{name:"Ask someone to confirm the date"}).click();
  await expect(card.getByRole("button",{name:"Prefer a task in Ondatrace instead?"})).toBeVisible();
  await card.getByLabel("Find someone").fill("priya");
  await card.getByRole("button",{name:/Priya Rao/}).click();
  await expect(card.getByLabel("Recipient email address")).toHaveValue("priya@acme.com");
  await card.getByRole("button",{name:"Send in Zoom",exact:true}).click();
  await expect(card.getByText("The provider accepted your message to priya@acme.com.")).toBeVisible();
  expect(await page.evaluate(()=>calls.filter(c=>c.name==="request_date_check").length)).toBe(0);
});
