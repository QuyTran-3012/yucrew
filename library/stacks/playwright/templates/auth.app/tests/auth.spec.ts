import { test, expect } from '@playwright/test';
import { stat } from 'node:fs/promises';
import { withAuthState } from './auth';

test('member session', async ({ browser }, testInfo) => {
  const base = process.env.SERVER_URL!;
  const variant = process.env.AUTH_VARIANT!;
  await withAuthState(browser, testInfo.parallelIndex, `${base}/login?variant=${variant}`, async (state) => {
    expect((await stat(state)).mode & 0o777).toBe(0o600);
    const context = await browser.newContext({ storageState: state });
    try {
      const page = await context.newPage();
      const response = await page.goto(`${base}/member?variant=${variant}`);
      expect(response?.status()).toBe(200);
      await expect(page.getByText('Member area')).toBeVisible();
    } finally {
      await context.close();
    }
  });
});
