// library-expected: route-body
import { test } from 'node:test';
import assert from 'node:assert/strict';
test('route-body', async () => {
  const send = body => fetch(process.env.AEGIS_BASE_URL + '/api/sample', { method: 'POST', body });
  assert.equal((await send('{"name":"Example"}')).status, 200);
  const invalid = await send('{');
  assert.equal(invalid.status, 400);
  assert.deepEqual(await invalid.json(), { error: 'invalid_body' });
  const large = await send('x'.repeat(2049));
  assert.equal(large.status, 413);
});
