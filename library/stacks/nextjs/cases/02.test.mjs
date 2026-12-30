// library-expected: published-route
import { test } from 'node:test';
import assert from 'node:assert/strict';
test('published-route', async () => {
  const base = process.env.AEGIS_BASE_URL;
  await fetch(base + '/publish', { method: 'POST' });
  const page = await fetch(base + '/handbook/setup');
  assert.match(await page.text(), /Cài đặt/);
  const missing = await fetch(base + '/handbook/missing');
  assert.equal(missing.status, 404);
});
