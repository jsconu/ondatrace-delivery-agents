import { test, expect } from '@playwright/test';

async function openDecision(page, mode) {
  await page.addInitScript((mode) => {
    if (window !== window.top) return;
    window.decisionSends = 0;
    window.addEventListener('message', (event) => {
      const message = event.data;
      if (message?.method !== 'tools/call') return;
      const name = message.params.name;
      const respond = (value) => document.querySelector('iframe').contentWindow.postMessage({
        jsonrpc:'2.0', id:message.id, result:{content:[{type:'text',text:JSON.stringify(value)}],
          structuredContent:{result:JSON.stringify(value)}}}, '*');
      if (name === 'decide_proposal') {
        event.stopImmediatePropagation();
        window.calls.push({name, args:message.params.arguments});
        window.decisionSends++;
        const value = {proposal_id:mode === 'wrong-receipt' ? '99999999-9999-4999-8999-999999999999' : message.params.arguments.proposal_id,
          status:mode === 'wrong-status' ? 'rejected' : 'accepted',
          applied:mode === 'bad-applied' ? 'yes' : mode === 'judgment-only' ? false : true,
          message:'Approved. The change is now in the project.'};
        if (mode === 'refresh-user-switch') window.changeUser();
        if (mode === 'delayed') window.releaseDecision = () => respond(value);
        else if (mode === 'replayed') respond({duplicate:true,note:'Already recorded'});
        else respond(value);
      } else if (name === 'open_ondatrace' && window.decisionSends && mode === 'refresh-failure') {
        event.stopImmediatePropagation();
        respond({error:'Refresh interrupted'});
      }
    }, true);
  }, mode);
  await page.goto('/?scenario=decide');
  const card = page.frameLocator('iframe');
  await expect(card.locator('#scope')).toContainText('Pilot PMO');
  await card.getByRole('button',{name:'Review change'}).click();
  await card.getByRole('button',{name:'Approve change',exact:true}).click();
  return card;
}

test('a successful decision survives a subsequent list-refresh failure', async ({page}) => {
  const card = await openDecision(page,'refresh-failure');
  await card.getByRole('button',{name:'Yes, approve',exact:true}).click();
  await expect(card.locator('#notice')).toContainText(/approved|saved/i);
  await expect(card.getByRole('button',{name:'Yes, approve',exact:true})).toBeDisabled();
  expect(await page.evaluate(()=>window.decisionSends)).toBe(1);
});

for (const mode of ['wrong-receipt','wrong-status','bad-applied']) {
  test(`${mode}: an unverified decision cannot be announced as success`, async ({page}) => {
    const card = await openDecision(page,mode);
    await card.getByRole('button',{name:'Yes, approve',exact:true}).click();
    await expect(card.locator('#notice')).toContainText(/receipt|could not confirm|matching/i);
    await expect(card.getByRole('button',{name:'Yes, approve',exact:true})).toBeDisabled();
  });
}

test('rapid double activation sends only one decision', async ({page}) => {
  const card = await openDecision(page,'delayed');
  await card.getByRole('button',{name:'Yes, approve',exact:true}).dblclick();
  await expect.poll(()=>page.evaluate(()=>window.decisionSends)).toBe(1);
  await expect(card.getByRole('button',{name:'Yes, approve',exact:true})).toBeDisabled();
  await page.evaluate(()=>window.releaseDecision());
  await expect(card.locator('#notice')).toContainText('Approved.');
});

test('a decision response from the previous user cannot overwrite the current card', async ({page}) => {
  const card = await openDecision(page,'delayed');
  await card.getByRole('button',{name:'Yes, approve',exact:true}).click();
  await page.evaluate(()=>window.changeUser());
  await card.getByRole('button',{name:'← Back to Today',exact:true}).click();
  await card.getByRole('button',{name:'Refresh saved information',exact:true}).click();
  await page.evaluate(()=>window.releaseDecision());
  await expect(card.locator('#notice')).not.toContainText('Approved.');
});

test('a user change discovered by the post-save refresh cannot announce the previous users success', async ({page}) => {
  const card = await openDecision(page,'refresh-user-switch');
  await card.getByRole('button',{name:'Yes, approve',exact:true}).click();
  await expect(card.locator('#today-summary')).toBeVisible();
  await expect(card.locator('#notice')).not.toContainText('Approved.');
});

test('a generic replay receipt never invents a new approval', async ({page}) => {
  const card = await openDecision(page,'replayed');
  await card.getByRole('button',{name:'Yes, approve',exact:true}).click();
  await expect(card.locator('#notice')).toContainText('already recorded');
  await expect(card.locator('#notice')).not.toContainText('Approved.');
});

test('a recorded judgment is not described as an applied project change', async ({page}) => {
  const card = await openDecision(page,'judgment-only');
  await card.getByRole('button',{name:'Yes, approve',exact:true}).click();
  await expect(card.locator('#notice')).toContainText('The decision was recorded');
  await expect(card.locator('#notice')).not.toContainText('now in the project');
});
