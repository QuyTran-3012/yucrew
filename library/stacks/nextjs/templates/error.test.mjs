// library-expected: boundary-retry
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { chromium } from 'playwright-core';
test('boundary-retry', async () => {
  const browser = await chromium.launch({ args: ['--no-sandbox'] });
  try {
    const page = await browser.newPage();
    await page.goto(process.env.AEGIS_BASE_URL + '/sample');
    await page.getByRole('button', { name: 'Fail' }).click();
    assert.equal(await page.getByRole('alert').getByText('Unable to load.').count(), 1);
    assert.ok(!(await page.locator('body').innerText()).includes('db.internal'), 'message-hidden');
    await page.getByRole('button', { name: 'Retry' }).click();
    await page.getByText('Ready').waitFor();
    assert.equal(await page.getByText('Ready').count(), 1);
  } finally { await browser.close(); }
});
