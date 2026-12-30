import { expect, test } from '@playwright/test';

test('shows the saved request', async ({ page }) => {
  await page.setContent(`
    <main>
      <h1>Requests</h1>
      <p role="status">Saved</p>
    </main>
  `);
  await test.step('check the result', async () => {
    await expect(page.getByRole('status')).toHaveText('Saved');
  });
});
