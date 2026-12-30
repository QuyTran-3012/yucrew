import { test } from '@playwright/test';
import { ItemsPage } from './items-page';

test('save an item', async ({ page }) => {
  const variant = process.env.PAGE_VARIANT;
  const label = variant === 'unnamed' ? '' : 'Save';
  const state = variant === 'unchanged' ? 'Pending' : 'Saved';
  await page.setContent(`<label>Item <input></label>
    <button onclick="const saved = document.querySelector('input').value === 'Notebook';
      document.querySelector('[role=status]').textContent = saved ? '${state}' : 'Refused'">${label}</button>
    <p role="status"></p>`);
  await new ItemsPage(page).save('Notebook');
});
