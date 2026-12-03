import { test, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';

const css = readFileSync(new URL('../../static/style.css', import.meta.url), 'utf8');
const source = readFileSync(new URL('../../templates/_finding_message.html', import.meta.url), 'utf8');
const options = '<option value="">Choose a sending account</option>' +
  ['outlook', 'zoom', 'webex', 'slack'].map(p => `<option value="${p}" data-provider="${p}" data-transport="${p}">${p}</option>`).join('');
const form = source.match(/<form\b[\s\S]*?<\/form>/)[0]
  .replace(/{% for account[\s\S]*?{% endfor %}/, options)
  .replace(/{{[\s\S]*?}}/g, '').replace(/{%[\s\S]*?%}/g, '');

test('recipient follows the selected sending option without leaking into Slack submission', async ({ page }) => {
  await page.route('**/static/*', async route => {
    const filename = new URL(route.request().url()).pathname.split('/').pop();
    await route.fulfill({ contentType: 'text/javascript', body: readFileSync(new URL(`../../static/${filename}`, import.meta.url), 'utf8') });
  });
  await page.goto('/');
  await page.setContent(`<style>${css}</style>${form}<script type="module" src="/static/provider-picker.js"></script>`);
  const select = page.locator('select[name=connection_id]');
  const recipient = page.locator('input[name=destination]');
  const picker = page.getByRole('combobox', { name: 'Send using', exact: true });
  await expect(picker).toBeVisible();
  await expect(select).toBeHidden();
  await expect(recipient).toBeHidden();
  await expect(recipient).toBeDisabled();
  for (const provider of ['outlook', 'zoom', 'webex']) {
    await picker.click();
    await page.getByRole('option', { name: provider, exact: true }).click();
    await expect(recipient).toBeVisible();
    await expect(recipient).toBeEnabled();
    await expect(recipient).toHaveAttribute('required', '');
  }
  await recipient.fill('person@example.invalid');
  await picker.click();
  await page.getByRole('option', { name: 'slack', exact: true }).click();
  await expect(recipient).toBeHidden();
  await expect(recipient).toBeDisabled();
  expect(await page.locator('form').evaluate(f => new FormData(f).has('destination'))).toBe(false);
  await picker.click();
  await page.getByRole('option', { name: 'outlook', exact: true }).click();
  await expect(recipient).toHaveValue('person@example.invalid');
});
