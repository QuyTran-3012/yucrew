import { expect, test } from '@playwright/test';

test('member saves and sees refusal', async ({ page }) => {
  const requests: string[] = [];
  await page.route('https://service.test/x', async (route) => {
    const name = route.request().postData() ?? '';
    requests.push(name);
    await route.fulfill({ status: name === 'Lan' ? 200 : 403, headers: { 'access-control-allow-origin': '*' } });
  });
  await page.setContent(`
<label>Name <input name="member"></label>
<button>Save</button>
<p role="status"></p>
<script>
      document.querySelector('button').addEventListener('click', async () => {
        const name = document.querySelector('input').value;
        const result = await fetch('https://service.test/x', {
          method: 'POST', body: name
        });
        document.querySelector('[role=status]').textContent = result.ok ? 'Saved' : 'Refused';
      });
</script>
  `);

  const member = page.getByRole('textbox', { name: 'Name' });
  const save = page.getByRole('button', { name: 'Save' });
  await member.fill('Lan');
  await save.click();
  await expect(page.getByRole('status')).toHaveText('Saved');
  await member.fill('Mai');
  await save.click();
  await expect(page.getByRole('status')).toHaveText('Refused');
  expect(requests).toEqual(['Lan', 'Mai']);
});
