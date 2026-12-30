// library-expected: playwright/missing-playwright-await
import { expect, test } from '@playwright/test';

test('shows the saved request', async ({ page }) => {
  await page.setContent(`
    <main>
      <h1>Requests</h1>
      <p role="status">Saved</p>
    </main>
  `);
  expect(page.getByRole('status')).toHaveText('Saved');
});
