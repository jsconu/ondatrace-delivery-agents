import { test, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';

const css = readFileSync(new URL('../../static/style.css', import.meta.url), 'utf8');
const project = readFileSync(new URL('../../templates/project_detail.html', import.meta.url), 'utf8');
const projectForm = project.match(/<form\b[^>]*action="[^"]*\/people"[\s\S]*?<\/form>/)[0]
  .replace(/{%[\s\S]*?%}/g, '').replace(/{{[\s\S]*?}}/g, 'Fictional person');

for (const theme of ['light', 'dark']) {
  for (const width of [1280, 768, 390]) {
    test(`project action aligns with fields at ${width}px in ${theme}`, async ({ page }) => {
      await page.setViewportSize({ width, height: 700 });
      await page.setContent(`<html data-theme="${theme}"><style>${css}</style><body><main style="margin:0;padding:16px">${projectForm}</main></body></html>`);
      const button = await page.getByRole('button', { name: 'Add to project', exact: true }).boundingBox();
      const fields = await page.locator('select').all();
      for (const field of fields) {
        const box = await field.boundingBox();
        expect(box.x + box.width).toBeLessThanOrEqual(width);
        if (box.y < button.y + button.height && box.x + box.width <= button.x) {
          expect(Math.abs(box.y + box.height - button.y - button.height)).toBeLessThan(1);
        }
      }
      expect(button.x + button.width).toBeLessThanOrEqual(width);
    });
  }
}

for (const group of ['actions', 'quick-links', 'finding-foot']) {
  test(`${group} keeps adjacent form buttons on one horizontal line`, async ({ page }) => {
    await page.setContent(`<style>${css}</style><div class="${group}">
      <form class="inline-form"><button>Accept</button></form>
      <form class="inline-form"><button>Defer</button></form>
      <form class="inline-form"><button>Reject</button></form></div>`);
    const centers = await page.locator('button').evaluateAll(buttons => buttons.map(b => {
      const r = b.getBoundingClientRect(); return r.y + r.height / 2;
    }));
    expect(Math.max(...centers) - Math.min(...centers)).toBeLessThan(1);
  });
}
