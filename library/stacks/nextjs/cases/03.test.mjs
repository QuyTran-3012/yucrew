// library-expected: fresh-rate
import { test } from 'node:test';
import assert from 'node:assert/strict';
test('fresh-rate', async () => {
  const base = process.env.AEGIS_BASE_URL;
  await fetch(base + '/origin', { method: 'POST', body: '25000' });
  assert.match(await (await fetch(base + '/rate')).text(), />25000</);
  await fetch(base + '/origin', { method: 'POST', body: '25100' });
  assert.equal(await (await fetch(base + '/origin')).text(), '25100');
  assert.match(await (await fetch(base + '/rate')).text(), />25100</);
});
