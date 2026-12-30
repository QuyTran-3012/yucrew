// library-expected: inventory-updates
import { test } from 'node:test';
import assert from 'node:assert/strict';
test('inventory-updates', async () => {
  const base = process.env.AEGIS_BASE_URL;
  await fetch(base + '/stock?value=12', { method: 'POST' });
  assert.match(await (await fetch(base + '/inventory')).text(), />12</);
  await fetch(base + '/stock?value=9', { method: 'POST' });
  assert.match(await (await fetch(base + '/inventory')).text(), />9</);
});
